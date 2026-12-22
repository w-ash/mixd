import { GitBranch, LayoutTemplate, Plus, Upload } from "lucide-react";
import { useMemo } from "react";
import { Link } from "react-router";

import type { ScheduleResponse } from "#/api/generated/model";
import { useListSchedulesApiV1SchedulesGet } from "#/api/generated/schedules/schedules";
import { useListWorkflowsApiV1WorkflowsGet } from "#/api/generated/workflows/workflows";
import { STALE } from "#/api/query-client";
import { PageHeader } from "#/components/layout/PageHeader";
import { EmptyState } from "#/components/shared/EmptyState";
import { QueryStates } from "#/components/shared/QueryStates";
import { ResponsiveTable } from "#/components/shared/ResponsiveTable";
import { ListRowsSkeleton } from "#/components/shared/skeletons";
import { TablePagination } from "#/components/shared/TablePagination";
import { Button } from "#/components/ui/button";
import {
  Table,
  TableBody,
  TableHead,
  TableHeader,
  TableRow,
} from "#/components/ui/table";
import { TemplateGalleryDialog } from "#/components/workflow/TemplateGalleryDialog";
import { WorkflowRow } from "#/components/workflow/WorkflowRow";
import { useWorkflowExecutionContext } from "#/contexts/WorkflowExecutionContext";
import { useActiveRunWorkflowIds } from "#/hooks/useActiveRuns";
import { usePagination } from "#/hooks/usePagination";
import { useWorkflowImport } from "#/hooks/useWorkflowImport";
import { formatNextRun, isScheduleFailing } from "#/lib/schedule";

/** "New Workflow" + "From template" + "Import" — shared by header and empty state. */
function NewWorkflowActions() {
  const { open, inputRef, inputProps } = useWorkflowImport();

  return (
    <>
      <Button size="sm" variant="outline" className="gap-1.5" onClick={open}>
        <Upload className="size-3.5" />
        Import
      </Button>
      <input ref={inputRef} {...inputProps} />
      <TemplateGalleryDialog
        trigger={
          <Button size="sm" variant="outline" className="gap-1.5">
            <LayoutTemplate className="size-3.5" />
            From template
          </Button>
        }
      />
      <Button size="sm" asChild className="gap-1.5">
        <Link to="/workflows/new">
          <Plus className="size-3.5" />
          New Workflow
        </Link>
      </Button>
    </>
  );
}

export function Workflows() {
  const { page, limit, offset, setPage } = usePagination(0);
  const ctx = useWorkflowExecutionContext();
  // Two sources, deliberately distinct: the server knows about every in-flight
  // run (scheduler, another tab, another device); the context knows which one
  // THIS tab is streaming, and therefore which rows its single SSE slot blocks.
  const runningWorkflowIds = useActiveRunWorkflowIds();
  const localRunWorkflowId = ctx.isExecuting ? ctx.workflowId : null;

  // Templates live in the gallery now, not the list — this is purely the
  // user's own, editable workflows.
  const { data, isLoading, isLoadingError, error } =
    useListWorkflowsApiV1WorkflowsGet(
      { limit, offset },
      { query: { staleTime: STALE.SLOW, placeholderData: (prev) => prev } },
    );

  const response = data?.status === 200 ? data.data : undefined;
  const workflows = response?.data ?? [];
  const total = response?.total ?? 0;
  const totalPages = total > 0 ? Math.ceil(total / limit) : 1;

  // One fetch powers both the "Next run" column and the failing-schedule marker
  // — no per-row N+1. Map each workflow to its whole schedule for O(1) lookup;
  // the row derives next-run and failing state from it.
  const { data: schedulesData } = useListSchedulesApiV1SchedulesGet({
    query: { staleTime: STALE.SLOW },
  });
  const scheduleByWorkflow = useMemo(() => {
    const map = new Map<string, ScheduleResponse>();
    const rows = schedulesData?.status === 200 ? schedulesData.data.data : [];
    for (const s of rows) {
      if (s.target_type === "workflow" && s.workflow_id) {
        map.set(s.workflow_id, s);
      }
    }
    return map;
  }, [schedulesData]);

  function rowSchedule(workflowId: string) {
    const s = scheduleByWorkflow.get(workflowId);
    return {
      nextRun:
        s && s.status === "enabled" && s.next_run_at ? formatNextRun(s) : null,
      scheduleFailing: s ? isScheduleFailing(s) : false,
    };
  }

  return (
    <div>
      <title>Workflows — Mixd</title>
      <PageHeader
        title="Workflows"
        description="Declarative pipelines that compose your music criteria into playlists."
        action={<NewWorkflowActions />}
      />

      <QueryStates
        loading={isLoading}
        isError={isLoadingError}
        error={error}
        errorHeading="Failed to load workflows"
        skeleton={
          <ListRowsSkeleton
            rows={6}
            bars={["h-5 w-52", "h-5 w-10", "h-5 w-10", "h-5 w-20", "h-5 w-32"]}
          />
        }
        isEmpty={workflows.length === 0}
        empty={
          <EmptyState
            icon={<GitBranch className="size-10" />}
            heading="No workflows yet"
            description="Workflows define how your music is filtered, sorted, and assembled into playlists. Start from a template or build one from scratch."
            action={<NewWorkflowActions />}
          />
        }
      >
        <ResponsiveTable
          cards={
            <div className="flex flex-col gap-2">
              {workflows.map((wf) => (
                <WorkflowRow
                  key={wf.id}
                  wf={wf}
                  runningWorkflowIds={runningWorkflowIds}
                  localRunWorkflowId={localRunWorkflowId}
                  variant="card"
                  {...rowSchedule(wf.id)}
                />
              ))}
            </div>
          }
          table={
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead fit="flex">Name</TableHead>
                  <TableHead fit="hide-second" className="text-right">
                    Tasks
                  </TableHead>
                  <TableHead fit="hide-second" className="text-right">
                    Runs
                  </TableHead>
                  <TableHead className="pl-6">Last Run</TableHead>
                  <TableHead>Next Run</TableHead>
                  <TableHead fit="hide-second" className="text-right">
                    Updated
                  </TableHead>
                  <TableHead>
                    <span className="sr-only">Actions</span>
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {workflows.map((wf) => (
                  <WorkflowRow
                    key={wf.id}
                    wf={wf}
                    runningWorkflowIds={runningWorkflowIds}
                    localRunWorkflowId={localRunWorkflowId}
                    variant="table"
                    {...rowSchedule(wf.id)}
                  />
                ))}
              </TableBody>
            </Table>
          }
        />

        <TablePagination
          page={Math.min(page, totalPages)}
          totalPages={totalPages}
          total={total}
          limit={limit}
          onPageChange={setPage}
        />
      </QueryStates>
    </div>
  );
}
