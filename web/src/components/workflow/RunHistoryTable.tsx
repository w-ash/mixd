/**
 * Canonical execution-history ledger for a workflow.
 *
 * The single place a run's status/duration/tracks/time appears — the status
 * panel above never duplicates it. Row one is the most recent run, so when the
 * workflow is idle this table *is* the "last run" view. The "Started" column
 * uses relative time ("2h ago") for at-a-glance temporal context, falling back
 * to an absolute date past a week.
 */

import { Link } from "react-router";

import type { WorkflowRunSummarySchema } from "#/api/generated/model";
import { ResponsiveTable } from "#/components/shared/ResponsiveTable";
import { RunStatusBadge } from "#/components/shared/RunStatusBadge";
import { SectionHeader } from "#/components/shared/SectionHeader";
import { TableCard } from "#/components/shared/TableCard";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "#/components/ui/table";
import { formatDuration, formatRelativeTime } from "#/lib/format";
import { pluralize } from "#/lib/pluralize";
import { numericCellClass } from "#/lib/utils";

export function RunHistoryTable({
  runs,
  workflowId,
}: {
  runs: WorkflowRunSummarySchema[];
  workflowId: string;
}) {
  if (runs.length === 0) return null;

  return (
    <section className="mt-8 space-y-3">
      <SectionHeader title="Execution History" />
      <ResponsiveTable
        cards={
          <div className="flex flex-col gap-2">
            {runs.map((run) => (
              <TableCard key={`${run.id}-card`}>
                <div className="flex flex-wrap items-center gap-2">
                  <Link
                    to={`/workflows/${workflowId}/runs/${run.id}`}
                    // The link covers the card, so all of it is the touch target.
                    className="font-mono text-sm text-text transition-colors after:absolute after:inset-0 hover:text-primary"
                  >
                    #{run.run_number}
                  </Link>
                  <RunStatusBadge status={run.status} />
                </div>
                <div className="mt-1 flex flex-wrap items-baseline gap-x-3 gap-y-1 font-mono text-xs text-text-muted">
                  <span>Duration {formatDuration(run.duration_ms)}</span>
                  <span>
                    {run.output_track_count == null
                      ? "— tracks"
                      : pluralize(run.output_track_count, "track")}
                  </span>
                  <span>
                    Started{" "}
                    {formatRelativeTime(run.started_at ?? run.created_at)}
                  </span>
                </div>
              </TableCard>
            ))}
          </div>
        }
        table={
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="w-16">Run</TableHead>
                <TableHead>Status</TableHead>
                <TableHead className="text-right">Duration</TableHead>
                <TableHead className="text-right">Tracks</TableHead>
                <TableHead className="text-right">Started</TableHead>
                <TableHead className="w-16" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {runs.map((run) => (
                <TableRow key={run.id}>
                  <TableCell className="font-mono text-xs text-text-muted">
                    #{run.run_number}
                  </TableCell>
                  <TableCell>
                    <RunStatusBadge status={run.status} />
                  </TableCell>
                  <TableCell className={numericCellClass}>
                    {formatDuration(run.duration_ms)}
                  </TableCell>
                  <TableCell className={numericCellClass}>
                    {run.output_track_count ?? "—"}
                  </TableCell>
                  <TableCell className="text-right text-xs text-text-muted">
                    {formatRelativeTime(run.started_at ?? run.created_at)}
                  </TableCell>
                  <TableCell className="text-right">
                    <Link
                      to={`/workflows/${workflowId}/runs/${run.id}`}
                      className="text-xs text-text-muted transition-colors hover:text-text"
                    >
                      View
                    </Link>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        }
      />
    </section>
  );
}
