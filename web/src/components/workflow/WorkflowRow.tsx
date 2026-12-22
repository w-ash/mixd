import { AlertTriangle, CalendarClock, Copy, Pencil, Play } from "lucide-react";
import { memo } from "react";
import { Link } from "react-router";
import type { WorkflowSummarySchema } from "#/api/generated/model";
import { useBackLinkState } from "#/components/shared/BackLink";
import { RunStatusBadge } from "#/components/shared/RunStatusBadge";
import { TableCard } from "#/components/shared/TableCard";
import { TitleLink } from "#/components/shared/TitleLink";
import { IconButton } from "#/components/ui/icon-button";
import { TableCell, TableRow } from "#/components/ui/table";
import { useDuplicateWorkflow } from "#/hooks/useDuplicateWorkflow";
import { useWorkflowExecution } from "#/hooks/useWorkflowExecution";
import { formatDate } from "#/lib/format";
import { pluralize, pluralSuffix } from "#/lib/pluralize";
import { numericCellClass } from "#/lib/utils";

/** Inline run button for a single workflow row. */
function WorkflowRunButton({
  workflowId,
  disabled,
  isRunning,
}: {
  workflowId: string;
  disabled: boolean;
  /** Server-side truth: this workflow has a run in flight, wherever it began. */
  isRunning: boolean;
}) {
  const { isExecuting, execute } = useWorkflowExecution(workflowId);
  const spinning = isExecuting || isRunning;

  return (
    <IconButton
      label={spinning ? "Workflow is running" : "Run workflow"}
      pending={spinning}
      disabled={disabled}
      onClick={execute}
      className="text-text-muted"
    >
      <Play className="size-3.5" />
    </IconButton>
  );
}

/**
 * Edit + Duplicate + Run buttons. Every workflow is user-owned and editable,
 * so there is no template/custom fork — the same actions apply to every row.
 * Reused by both the desktop table row and the mobile card.
 */
export function WorkflowRowActions({
  wf,
  runningWorkflowIds,
  localRunWorkflowId,
}: {
  wf: WorkflowSummarySchema;
  /** Workflows with a server-side run in flight (any origin). */
  runningWorkflowIds: ReadonlySet<string>;
  /** The workflow this tab is streaming, if any. */
  localRunWorkflowId: string | null;
}) {
  // Two independent reasons a Run button is unavailable, deliberately kept
  // apart. The backend's uq_workflow_runs_active index is per-workflow, so a
  // run elsewhere only blocks THAT workflow — but this tab has a single SSE
  // slot, so a local run blocks every OTHER row.
  const isRunning = runningWorkflowIds.has(wf.id);
  const localSlotBusy =
    localRunWorkflowId !== null && localRunWorkflowId !== wf.id;

  const duplicate = useDuplicateWorkflow();

  return (
    // Under touch, the gap keeps each button's 44px target clear of the next.
    <div className="flex items-center gap-1 pointer-coarse:gap-3">
      <IconButton label="Edit workflow" className="text-text-muted" asChild>
        <Link to={`/workflows/${wf.id}/edit`}>
          <Pencil className="size-3.5" />
        </Link>
      </IconButton>
      <IconButton
        label="Duplicate workflow"
        className="text-text-muted"
        pending={duplicate.isPending}
        onClick={() => duplicate.mutate({ workflowId: wf.id })}
      >
        <Copy className="size-3.5" />
      </IconButton>
      <WorkflowRunButton
        workflowId={wf.id}
        disabled={localSlotBusy}
        isRunning={isRunning}
      />
    </div>
  );
}

/** When the workflow's schedule runs it next. */
function NextRun({ label }: { label: string }) {
  return (
    <span className="inline-flex items-center gap-1 font-display">
      <CalendarClock className="size-3" aria-hidden="true" />
      {label}
    </span>
  );
}

/** Marker shown when a workflow's schedule is in a failed streak. */
function FailingMarker() {
  return (
    <span
      className="inline-flex items-center gap-1 font-display text-status-expired"
      title="Recent scheduled runs failed"
    >
      <AlertTriangle className="size-3" />
      Failing
    </span>
  );
}

/**
 * Single workflow-row renderer used by both the mobile card list and the
 * desktop table (ResponsiveTable swaps between them at the @2xl threshold).
 * `variant` picks the wrapper; the title link, last-run summary, and
 * `<WorkflowRowActions>` are identical between the two.
 */
export const WorkflowRow = memo(function WorkflowRow({
  wf,
  runningWorkflowIds,
  localRunWorkflowId,
  variant,
  nextRun = null,
  scheduleFailing = false,
}: {
  wf: WorkflowSummarySchema;
  /** Workflows with a server-side run in flight (any origin). */
  runningWorkflowIds: ReadonlySet<string>;
  /** The workflow this tab is streaming, if any. */
  localRunWorkflowId: string | null;
  variant: "card" | "table";
  /** Pre-formatted next-run label for an enabled schedule, or null if none. */
  nextRun?: string | null;
  /** True when the workflow's schedule has a non-zero failure streak. */
  scheduleFailing?: boolean;
}) {
  const backState = useBackLinkState();
  // A live run outranks the last finished one.
  const isRunning = runningWorkflowIds.has(wf.id);
  const status = isRunning ? "running" : wf.last_run?.status;
  const runCount = wf.successful_run_count ?? 0;
  const actions = (
    <WorkflowRowActions
      wf={wf}
      runningWorkflowIds={runningWorkflowIds}
      localRunWorkflowId={localRunWorkflowId}
    />
  );

  if (variant === "card") {
    return (
      <TableCard trailing={actions}>
        <TitleLink to={`/workflows/${wf.id}`} viewTransition state={backState}>
          {wf.name}
        </TitleLink>
        {wf.description && (
          <p className="mt-0.5 line-clamp-1 text-xs text-text-muted">
            {wf.description}
          </p>
        )}
        <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-text-muted">
          <span className="tabular-nums">
            {pluralize(wf.task_count, "task")}
          </span>
          {runCount > 0 && (
            <span className="tabular-nums">{pluralize(runCount, "run")}</span>
          )}
          {status && <RunStatusBadge status={status} />}
          {nextRun && <NextRun label={nextRun} />}
          {scheduleFailing && <FailingMarker />}
          <span>Updated {formatDate(wf.updated_at)}</span>
        </div>
      </TableCard>
    );
  }

  return (
    <TableRow>
      <TableCell fit="flex">
        <TitleLink to={`/workflows/${wf.id}`} viewTransition state={backState}>
          {wf.name}
        </TitleLink>
        {wf.description && (
          <p
            className="mt-0.5 truncate text-xs text-text-muted"
            title={wf.description}
          >
            {wf.description}
          </p>
        )}
      </TableCell>
      <TableCell fit="hide-second" className={numericCellClass}>
        {wf.task_count}
      </TableCell>
      <TableCell
        fit="hide-second"
        className={numericCellClass}
        title={`${runCount} successful run${pluralSuffix(runCount)}`}
      >
        {runCount > 0 ? (
          runCount
        ) : (
          <span className="text-text-faint">&mdash;</span>
        )}
      </TableCell>
      <TableCell className="pl-6">
        {status ? (
          <RunStatusBadge status={status} />
        ) : (
          <span className="text-xs text-text-faint">&mdash;</span>
        )}
      </TableCell>
      <TableCell className="text-xs text-text-muted">
        <div className="flex flex-col gap-0.5">
          {nextRun ? (
            <NextRun label={nextRun} />
          ) : (
            !scheduleFailing && <span className="text-text-faint">&mdash;</span>
          )}
          {scheduleFailing && <FailingMarker />}
        </div>
      </TableCell>
      <TableCell
        fit="hide-second"
        className="text-right text-xs text-text-muted"
      >
        {formatDate(wf.updated_at)}
      </TableCell>
      <TableCell className="text-right">
        <div className="flex justify-end">{actions}</div>
      </TableCell>
    </TableRow>
  );
});
