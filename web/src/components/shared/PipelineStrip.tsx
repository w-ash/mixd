/**
 * Compact inline pipeline visualization — the "run-first" hero element.
 *
 * Shows workflow tasks as category-colored dots connected by thin lines, on as
 * many rows as the width needs.
 * During execution, dots animate through pending → running → completed states.
 */

import { Check, Loader2, X } from "lucide-react";
import { memo } from "react";
import type { WorkflowTaskDefSchemaInput } from "#/api/generated/model";
import type { SubProgressUpdate } from "#/hooks/useWorkflowSSE";
import { formatProgressLabel } from "#/lib/eta";
import type { NodeStatus } from "#/lib/sse-types";
import { cn } from "#/lib/utils";
import { getNodeCategory } from "#/lib/workflow-config";

interface PipelineStripProps {
  tasks: WorkflowTaskDefSchemaInput[];
  nodeStatuses?: Map<string, NodeStatus>;
  isExecuting?: boolean;
  /**
   * True once the server has emitted run_accepted. Lets the strip
   * distinguish "Initializing…" (waiting for the first event from a
   * possibly cold-starting backend) from "Workflow accepted — starting
   * pipeline…" (server has accepted the run and Prefect is warming).
   */
  runAccepted?: boolean;
  /**
   * Latest sub-operation progress (e.g., per-track Last.fm enrichment).
   * Surfaces a third copy line under the step counter when present:
   * "Enriching 12/87 tracks · 12/sec · ETA 6s".
   */
  subProgress?: SubProgressUpdate | null;
  className?: string;
}

function StatusIcon({
  status,
}: {
  status: Exclude<NodeStatus["status"], "pending">;
}) {
  if (status === "running") {
    return (
      <Loader2
        className="size-3 animate-spin text-surface"
        role="img"
        aria-label="Running"
      />
    );
  }
  const Icon = status === "completed" ? Check : X;
  return (
    <Icon
      className="size-3 text-surface"
      strokeWidth={3}
      role="img"
      aria-label={status === "completed" ? "Completed" : "Failed"}
    />
  );
}

function PipelineStripImpl({
  tasks,
  nodeStatuses,
  isExecuting = false,
  runAccepted = false,
  subProgress = null,
  className,
}: PipelineStripProps) {
  // During execution: find current step for progress description
  const currentStep = nodeStatuses
    ? [...nodeStatuses.values()].find((s) => s.status === "running")
    : undefined;
  const completedCount = nodeStatuses
    ? [...nodeStatuses.values()].filter((s) => s.status === "completed").length
    : 0;
  const hasStatuses = nodeStatuses ? nodeStatuses.size > 0 : false;

  if (tasks.length === 0) return null;

  return (
    <div className={cn("space-y-3", className)}>
      {/* Steps wrap onto more rows. Each draws the line from the one before it,
          which the edge of the list hides for the first step of a row. */}
      <ol className="-m-1 flex flex-wrap gap-y-3 overflow-clip p-1">
        {tasks.map((task, i) => {
          const { Icon, accentColor, label } = getNodeCategory(task.type);
          const status = nodeStatuses?.get(task.id)?.status;
          const hasStarted = status !== undefined && status !== "pending";

          return (
            <li key={task.id} className="relative w-20">
              {i > 0 && (
                <span
                  aria-hidden="true"
                  className={cn(
                    "absolute top-3.5 right-full mr-2 h-px w-9 transition-colors duration-300",
                    status === "completed" || status === "running"
                      ? "bg-text-muted"
                      : "bg-border",
                  )}
                />
              )}
              <div
                className={cn(
                  "relative flex size-7 items-center justify-center rounded-full transition-all duration-300",
                  hasStarted ? "bg-current" : "bg-current/20",
                  status === "running" &&
                    "ring-2 ring-current ring-offset-1 ring-offset-surface",
                  status === "failed" &&
                    "ring-2 ring-destructive/50 ring-offset-1 ring-offset-surface",
                )}
                style={{ color: accentColor }}
                title={`${label}: ${task.id}`}
              >
                {hasStarted ? (
                  <StatusIcon status={status} />
                ) : (
                  <Icon
                    strokeWidth={1.5}
                    className="size-3.5"
                    aria-hidden="true"
                  />
                )}
              </div>
              <span className="mt-1.5 block font-display text-[11px] text-text-faint">
                {label}
              </span>
            </li>
          );
        })}
      </ol>

      {/* Progress bar during execution */}
      {isExecuting && (
        <div className="space-y-1.5">
          <div className="h-1 overflow-hidden rounded-full bg-surface-sunken">
            <div
              className="h-full rounded-full bg-primary transition-all duration-500 ease-out"
              style={{
                width: `${tasks.length > 0 ? (completedCount / tasks.length) * 100 : 0}%`,
              }}
            />
          </div>
          {currentStep ? (
            <>
              <p className="font-display text-xs text-text-muted">
                Step {currentStep.executionOrder}/{currentStep.totalNodes}
                {" \u2014 "}
                {getNodeCategory(currentStep.nodeType).label}
              </p>
              {subProgress && subProgress.total !== null && (
                <p className="font-mono text-[10px] text-text-faint tabular-nums">
                  {
                    formatProgressLabel({
                      current: subProgress.current,
                      total: subProgress.total,
                      message: subProgress.message,
                    }).label
                  }
                </p>
              )}
            </>
          ) : !hasStatuses ? (
            <p className="font-display text-xs text-text-muted animate-text-breathe">
              {runAccepted
                ? "Workflow accepted — starting pipeline…"
                : "Initializing…"}
            </p>
          ) : null}
        </div>
      )}
    </div>
  );
}

// Memoize so 1Hz freshness ticks in the parent context (now in a
// separate SSELivenessContext) don't re-render the pipeline strip.
// nodeStatuses Map identity changes on each node_status event, which
// is the only legitimate reason for this component to re-render.
export const PipelineStrip = memo(PipelineStripImpl);
