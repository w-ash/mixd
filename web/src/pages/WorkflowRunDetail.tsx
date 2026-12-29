import { useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Play } from "lucide-react";
import { useEffect, useMemo, useRef } from "react";
import { useParams } from "react-router";

import { isNotFound } from "#/api/client";
import {
  useGetWorkflowApiV1WorkflowsWorkflowIdGet,
  useGetWorkflowRunApiV1WorkflowsWorkflowIdRunsRunIdGet,
} from "#/api/generated/workflows/workflows";
import { STALE } from "#/api/query-client";
import { PageHeader } from "#/components/layout/PageHeader";
import { BackLink } from "#/components/shared/BackLink";
import { DetailFallback } from "#/components/shared/DetailFallback";
import { DetailField } from "#/components/shared/detail";
import { EmptyState } from "#/components/shared/EmptyState";
import { PipelineStrip } from "#/components/shared/PipelineStrip";
import { PlaylistPlace } from "#/components/shared/PlaylistPlace";
import { RunStatusBadge } from "#/components/shared/RunStatusBadge";
import { SectionHeader } from "#/components/shared/SectionHeader";
import { DetailHeaderSkeleton } from "#/components/shared/skeletons";
import { WorkflowGraph } from "#/components/shared/WorkflowGraph";
import { Button } from "#/components/ui/button";
import { Skeleton } from "#/components/ui/skeleton";
import {
  NODE_ROW_GRID_COLS,
  NodeExecutionRow,
} from "#/components/workflow/run-detail/NodeExecutionRow";
import { OutputTracksTable } from "#/components/workflow/run-detail/OutputTracksTable";
import {
  useAdoptRun,
  useWorkflowExecutionContext,
} from "#/contexts/WorkflowExecutionContext";
import { useActiveRun } from "#/hooks/useActiveRuns";
import { useIsMobile } from "#/hooks/useIsMobile";
import { useWorkflowExecution } from "#/hooks/useWorkflowExecution";
import { formatDate, formatDuration } from "#/lib/format";
import { pluralize } from "#/lib/pluralize";
import type { NodeStatus } from "#/lib/sse-types";
import { cn } from "#/lib/utils";
import type { PlaylistChanges } from "#/lib/workflow-config";
import { afterRunStateChanged } from "#/lib/workflow-queries";

/** Height of the pipeline: a strip below `lg`, and a graph above it. */
const PIPELINE_HEIGHT =
  "h-[9.75rem] sm:h-[5.75rem] lg:h-[clamp(20rem,45vh,40rem)]";

function RunDetailSkeleton() {
  return (
    <div>
      <DetailHeaderSkeleton hasActions />
      <div className="mb-6 flex gap-6">
        {["w-20", "w-14", "w-16"].map((width) => (
          <Skeleton key={width} className={cn("h-[2.375rem]", width)} />
        ))}
      </div>
      <Skeleton className={cn("w-full rounded-lg", PIPELINE_HEIGHT)} />
    </div>
  );
}

export function WorkflowRunDetail() {
  const { id, runId } = useParams<{ id: string; runId: string }>();
  const workflowId = id ?? "";
  const runIdStr = runId ?? "";
  const isMobile = useIsMobile();

  const { data, error } = useGetWorkflowRunApiV1WorkflowsWorkflowIdRunsRunIdGet(
    workflowId,
    runIdStr,
    { query: { staleTime: STALE.SLOW } },
  );

  const { data: workflowData } = useGetWorkflowApiV1WorkflowsWorkflowIdGet(
    workflowId,
    { query: { staleTime: STALE.SLOW } },
  );

  const { isExecuting, execute } = useWorkflowExecution(workflowId);

  // Server truth for "is a run in flight on this workflow".
  const { data: activeRun = null } = useActiveRun(workflowId);
  const { workflowId: drivingWorkflowId, nodeStatuses: liveNodeStatuses } =
    useWorkflowExecutionContext();

  // This page is scoped to one run, so it only goes live when the in-flight run
  // IS this run — opening an old run while a newer one streams must not hijack
  // the connection.
  const isThisRunLive = activeRun !== null && activeRun.id === runIdStr;

  // Whether the SSE node statuses in context actually describe THIS run. The
  // context holds one global map for whatever run this tab streams, so a run
  // adopted for another workflow would otherwise bleed its node statuses onto
  // this graph — node ids are definition-local (`source_1`), so they collide
  // readily between workflows.
  const contextDrivesThisRun =
    isThisRunLive && drivingWorkflowId === workflowId;

  // A run this tab did not start has no SSE stream and fires no mutation, so
  // nothing would otherwise invalidate the cached run row when it finishes — the
  // badge would fall back to the `running` status captured at page load and stay
  // there. Watching the live→ended edge is the one signal available here.
  const queryClient = useQueryClient();
  const wasLive = useRef(false);
  useEffect(() => {
    if (wasLive.current && !isThisRunLive) {
      afterRunStateChanged(queryClient);
    }
    wasLive.current = isThisRunLive;
  }, [isThisRunLive, queryClient]);

  useAdoptRun(workflowId, isThisRunLive ? activeRun : null);

  const run = data?.status === 200 ? data.data : undefined;
  const nodes = useMemo(() => run?.nodes ?? [], [run]);

  // Persisted node records are the base; live SSE events overlay them so the
  // graph advances as the run executes instead of showing the snapshot this
  // page happened to load with. Memoized so WorkflowGraph's `displayNodes`
  // memo survives unrelated re-renders.
  const nodeStatuses = useMemo(() => {
    const statuses = new Map<string, NodeStatus>();
    for (const node of nodes) {
      statuses.set(node.node_id, {
        nodeId: node.node_id,
        nodeType: node.node_type,
        status: node.status as NodeStatus["status"],
        executionOrder: node.execution_order ?? 0,
        totalNodes: nodes.length,
        durationMs: node.duration_ms,
        inputTrackCount: node.input_track_count ?? undefined,
        outputTrackCount: node.output_track_count ?? undefined,
        errorMessage: node.error_message ?? undefined,
      });
    }
    if (contextDrivesThisRun) {
      for (const [nodeId, status] of liveNodeStatuses) {
        statuses.set(nodeId, status);
      }
    }
    return statuses;
  }, [nodes, contextDrivesThisRun, liveNodeStatuses]);

  const sortedNodes = useMemo(
    () =>
      [...nodes].sort(
        (a, b) => (a.execution_order ?? 0) - (b.execution_order ?? 0),
      ),
    [nodes],
  );

  /** The playlists at a service that the run made or changed. */
  const playlists = sortedNodes.flatMap(({ node_id, node_details }) => {
    const changes = node_details?.playlist_changes as
      | PlaylistChanges
      | undefined;
    return changes?.connector && (changes.open_url || changes.open_hint)
      ? [{ ...changes, node_id, connector: changes.connector }]
      : [];
  });

  const workflow = workflowData?.status === 200 ? workflowData.data : undefined;
  const workflowName = workflow?.name ?? "Workflow";
  const back = (
    <BackLink to={`/workflows/${workflowId}`}>{workflowName}</BackLink>
  );

  if (!run || isNotFound(error)) {
    return (
      <DetailFallback
        noun="run"
        error={error}
        back={back}
        skeleton={<RunDetailSkeleton />}
      />
    );
  }

  const currentDefVersion = workflow?.definition_version ?? 1;

  const tasks = run.definition_snapshot.tasks ?? [];
  const outputTracks = (run.output_tracks ?? []) as Record<string, unknown>[];

  const versionMismatch =
    run.definition_version != null &&
    run.definition_version < currentDefVersion;

  return (
    <div>
      <title>{`Run #${run.run_number} — Mixd`}</title>
      {back}

      <PageHeader
        title={`Run #${run.run_number}`}
        description={`${workflowName} — definition v${run.definition_version ?? 1}`}
        action={
          <>
            {/* While this run streams, the persisted row still says "running" (or
                worse, "pending") until it finishes: the live status is the honest one. */}
            <RunStatusBadge
              status={isThisRunLive ? "running" : run.status}
              className="gap-1.5 px-3 py-1 text-xs"
            />
            <Button
              size="sm"
              disabled={isExecuting}
              onClick={execute}
              className="gap-1.5"
            >
              <Play className={cn("size-3.5", isExecuting && "animate-spin")} />
              {isExecuting ? "Running..." : "Run Again"}
            </Button>
          </>
        }
      />

      {/* Version mismatch warning */}
      {versionMismatch && (
        <div className="mb-6 flex items-center gap-2 rounded-lg border-l-2 border-primary bg-primary/5 px-4 py-3">
          <AlertTriangle className="size-3.5 shrink-0 text-primary" />
          <p className="font-display text-sm text-primary">
            Workflow definition has changed since this run (v
            {run.definition_version} → v{currentDefVersion}). Results may differ
            if re-run.
          </p>
        </div>
      )}

      <dl className="mb-6 flex flex-wrap gap-x-6 gap-y-2">
        {run.started_at && (
          <DetailField label="Started">
            {formatDate(run.started_at)}
          </DetailField>
        )}
        {run.duration_ms != null && (
          <DetailField label="Duration">
            {formatDuration(run.duration_ms)}
          </DetailField>
        )}
        {run.output_track_count != null && (
          <DetailField label="Output">
            {pluralize(run.output_track_count, "track")}
          </DetailField>
        )}
        {playlists.map(({ node_id, connector, open_url, open_hint }) => (
          <DetailField key={node_id} label="Playlist">
            <PlaylistPlace
              service={connector}
              url={open_url}
              hint={open_hint}
            />
          </DetailField>
        ))}
      </dl>

      {run.error_message && (
        <div className="mb-6 rounded-lg border border-destructive/30 bg-destructive/5 px-4 py-3">
          <p className="text-sm text-destructive">{run.error_message}</p>
        </div>
      )}

      {/* Definition snapshot with execution overlay. A graph that fits a small
          screen is too small to read, so there the steps wrap in a strip. */}
      {tasks.length === 0 ? (
        <EmptyState
          heading="No tasks in snapshot"
          description="The workflow definition snapshot has no tasks."
        />
      ) : isMobile ? (
        <div className="rounded-lg border border-border-muted bg-surface-elevated/50 p-5">
          <PipelineStrip
            tasks={tasks}
            nodeStatuses={nodeStatuses}
            isExecuting={isThisRunLive}
          />
        </div>
      ) : (
        <div
          className={cn(
            "rounded-lg border border-border-muted bg-surface-sunken",
            PIPELINE_HEIGHT,
          )}
        >
          <WorkflowGraph
            tasks={tasks}
            nodeStatuses={nodeStatuses.size > 0 ? nodeStatuses : undefined}
          />
        </div>
      )}

      {/* Per-node execution details (expandable) */}
      {sortedNodes.length > 0 && (
        <section className="mt-8 space-y-3">
          <SectionHeader title="Node Execution Details" />
          <div className={cn("grid grid-cols-1 gap-y-2", NODE_ROW_GRID_COLS)}>
            {sortedNodes.map((node) => (
              <NodeExecutionRow key={node.node_id} node={node} />
            ))}
          </div>
        </section>
      )}

      {/* Output tracks table */}
      <OutputTracksTable
        tracks={outputTracks}
        metricColumns={run.metric_columns ?? []}
      />
    </div>
  );
}
