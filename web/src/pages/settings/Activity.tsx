import { useInfiniteQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, Sparkles, Zap } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import type {
  OperationRunDetailSchema,
  OperationRunSummarySchema,
} from "#/api/generated/model";
import {
  getListOperationRunsApiV1OperationRunsGetQueryKey,
  listOperationRunsApiV1OperationRunsGet,
  useGetOperationRunApiV1OperationRunsRunIdGet,
} from "#/api/generated/operation-runs/operation-runs";
import { STALE } from "#/api/query-client";
import { PageHeader } from "#/components/layout/PageHeader";
import { EmptyState } from "#/components/shared/EmptyState";
import { OperationProgress } from "#/components/shared/OperationProgress";
import { QueryStates } from "#/components/shared/QueryStates";
import { RunStatusBadge } from "#/components/shared/RunStatusBadge";
import { BlocksSkeleton } from "#/components/shared/skeletons";
import { Button } from "#/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "#/components/ui/select";
import { Skeleton } from "#/components/ui/skeleton";
import { useFilterState } from "#/hooks/useFilterState";
import { useOperationProgress } from "#/hooks/useOperationProgress";
import { formatDateTime } from "#/lib/format";
import {
  isOperationGroup,
  OPERATION_GROUP_LABELS,
  operationLabel,
  runPath,
} from "#/lib/operation-types";
import { pluralize } from "#/lib/pluralize";
import { cn } from "#/lib/utils";

/**
 * Attribution badge for an assistant-initiated run. Sits next to the status
 * badge so agent activity is visible in the same log a human reads — trusting
 * the agent never requires trusting one's memory of the chat.
 */
function AssistantBadge() {
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-primary/15 px-2 py-0.5 font-display text-[10px] font-medium text-primary">
      <Sparkles className="size-2.5" aria-hidden />
      Assistant
    </span>
  );
}

/**
 * Attribution badge for an unattended run — a poll the app pulled in rather than
 * a button someone pressed.
 *
 * `initiated_by` alone only says nobody typed it; `trigger_detail` says which
 * surface asked, which is the question a run log has to answer when a user finds
 * imports they don't remember starting.
 */
function TriggerBadge({ detail }: { detail: string }) {
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-surface-inset px-2 py-0.5 font-display text-[10px] font-medium text-text-muted">
      <Zap className="size-2.5" aria-hidden />
      {describeTrigger(detail)}
    </span>
  );
}

/** Human label for a trigger_detail value. Workflow runs carry their run id. */
function describeTrigger(detail: string): string {
  if (detail === "web") return "Auto · app";
  if (detail === "mcp") return "Auto · assistant";
  if (detail.startsWith("workflow:")) return "Auto · workflow";
  return `Auto · ${detail}`;
}

function CountsLine({
  counts,
}: {
  counts: OperationRunSummarySchema["counts"];
}) {
  const entries = Object.entries(counts).filter(
    ([, v]) => typeof v === "number",
  );
  if (entries.length === 0) return null;
  return (
    <div className="flex flex-wrap gap-x-4 gap-y-1 font-mono text-xs text-text-muted">
      {entries.map(([k, v]) => (
        <span key={k}>
          {k}: <span className="text-text">{String(v)}</span>
        </span>
      ))}
    </div>
  );
}

type Issue = OperationRunDetailSchema["issues"][number];

/**
 * A headline or truncation notice: the reason the run is marked failed, or
 * "…and N more failures". Emitted by `failure_issues`
 * (`application/services/operation_outcome.py`), alongside the item failures.
 */
function isMessageIssue(issue: Issue): issue is Issue & { message: string } {
  return typeof issue.message === "string";
}

/** The item that an issue is about: an import names a track, an enrichment an
 *  album or an artist. */
function issueSubject(issue: Issue): string | undefined {
  return [issue.track, issue.album, issue.artist].find(
    (name) => typeof name === "string",
  );
}

/**
 * One issue, rendered by shape.
 *
 * The two shapes the backend emits read as prose; anything else keeps the raw
 * JSON so a new shape stays visible instead of being silently dropped. A partial
 * run can carry ~50 item failures, so that row stays compact: the item's name
 * reads first, the reason trails it muted, and `spotify_id` is demoted to a
 * tooltip — it's the "look this up" detail, not the finding.
 */
function IssueRow({ issue }: { issue: Issue }) {
  const subject = issueSubject(issue);
  if (subject && typeof issue.reason === "string") {
    return (
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <span
          className="min-w-0 grow basis-48 truncate font-body text-sm text-text"
          title={
            typeof issue.spotify_id === "string"
              ? `Spotify ID: ${issue.spotify_id}`
              : subject
          }
        >
          {subject}
        </span>
        <span className="max-w-full font-mono text-xs text-text-muted">
          {issue.reason}
        </span>
      </div>
    );
  }
  if (isMessageIssue(issue)) {
    return <p className="font-body text-sm text-text">{issue.message}</p>;
  }
  return (
    <pre className="whitespace-pre-wrap break-words font-mono text-xs text-text">
      {JSON.stringify(issue, null, 2)}
    </pre>
  );
}

function IssuesList({
  issues,
}: {
  issues: OperationRunDetailSchema["issues"];
}) {
  if (issues.length === 0) {
    return (
      <p className="text-sm text-text-muted">
        No issues recorded for this run.
      </p>
    );
  }
  return (
    <ul className="divide-y divide-border rounded border border-border bg-surface-sunken">
      {issues.map((issue, i) => (
        <li
          // biome-ignore lint/suspicious/noArrayIndexKey: issue list is append-only and stable per render
          key={i}
          className="px-3 py-2"
        >
          <IssueRow issue={issue} />
        </li>
      ))}
    </ul>
  );
}

function RunRowDetail({ runId }: { runId: string }) {
  const { data, isPending } =
    useGetOperationRunApiV1OperationRunsRunIdGet(runId);

  if (isPending) {
    return (
      <div className="px-4 py-3">
        <Skeleton className="h-16 w-full" />
      </div>
    );
  }
  if (data?.status !== 200) {
    return (
      <p className="px-4 py-3 text-sm text-destructive">
        Couldn't load run detail.
      </p>
    );
  }
  return (
    <div className="space-y-3 px-4 py-3">
      <CountsLine counts={data.data.counts} />
      <IssuesList issues={data.data.issues} />
    </div>
  );
}

/** Live progress of a run in flight, from the stream that its own card reads. */
function RunProgress({ operationId }: { operationId: string }) {
  const { progress } = useOperationProgress(operationId);
  return (
    progress && (
      <OperationProgress
        progress={progress}
        className="px-4 pb-4 pl-11 lg:pl-12"
      />
    )
  );
}

/** What a row says about its run, whether the row opens or leads elsewhere. */
function RunSummary({ run }: { run: OperationRunSummarySchema }) {
  const trigger =
    run.trigger_detail ?? (run.initiated_by === "schedule" ? "schedule" : null);
  return (
    <>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className="font-display font-medium text-text">
            {run.workflow
              ? `${run.workflow.name} · Run #${run.workflow.run_number}`
              : operationLabel(run.operation_type)}
          </span>
          <RunStatusBadge status={run.status} />
          {run.initiated_by === "assistant" && <AssistantBadge />}
          {trigger && <TriggerBadge detail={trigger} />}
        </div>
        <div className="truncate font-mono text-xs text-text-muted">
          Started {formatDateTime(run.started_at)}
          {run.ended_at && ` · ended ${formatDateTime(run.ended_at)}`}
        </div>
      </div>
      {run.issue_count > 0 && (
        <span className="shrink-0 font-mono text-xs text-text-muted">
          {pluralize(run.issue_count, "issue")}
        </span>
      )}
    </>
  );
}

const ROW_CLASS =
  "flex w-full items-center gap-3 px-4 py-3 text-left transition-colors hover:bg-surface-sunken lg:gap-4";

function RunRow({
  run,
  expanded,
  onToggle,
}: {
  run: OperationRunSummarySchema;
  expanded: boolean;
  onToggle: () => void;
}) {
  if (run.workflow) {
    return (
      <Link to={runPath(run)} className={ROW_CLASS}>
        <ChevronRight className="size-4 shrink-0 text-text-muted" aria-hidden />
        <RunSummary run={run} />
      </Link>
    );
  }
  return (
    <>
      <button
        type="button"
        className={ROW_CLASS}
        onClick={onToggle}
        aria-expanded={expanded}
      >
        <ChevronDown
          className={cn(
            "size-4 shrink-0 text-text-muted transition-transform duration-150",
            expanded && "rotate-180",
          )}
          aria-hidden
        />
        <RunSummary run={run} />
      </button>
      {run.status === "running" && run.operation_id && (
        <RunProgress operationId={run.operation_id} />
      )}
      {expanded && <RunRowDetail runId={run.id} />}
    </>
  );
}

const PAGE_SIZE = 20;
/** The filter's own value for "no filter": a select item can't be empty. */
const ALL_TYPES = "all";

export function Activity() {
  const { searchParams, setFilter } = useFilterState();
  const expandedRunId = searchParams.get("run");
  const [toggledRunId, setToggledRunId] = useState<string | null>(null);
  const [linkedRunId, setLinkedRunId] = useState<string | null>(null);
  const typeParam = searchParams.get("type");
  const type = isOperationGroup(typeParam) ? typeParam : undefined;

  const feed = useInfiniteQuery({
    queryKey: [
      ...getListOperationRunsApiV1OperationRunsGetQueryKey({ type }),
      "infinite",
    ],
    queryFn: ({ pageParam }) =>
      listOperationRunsApiV1OperationRunsGet({
        type,
        limit: PAGE_SIZE,
        cursor: pageParam ?? undefined,
      }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) =>
      last.status === 200 ? last.data.next_cursor : null,
    staleTime: STALE.FAST,
  });
  const listed = (feed.data?.pages ?? []).flatMap((page) =>
    page.status === 200 ? page.data.data : [],
  );
  // A link can name a run that is older than the pages loaded so far. That run
  // stays on the page after its row is closed; a row that was opened by hand
  // is listed already.
  if (
    expandedRunId !== null &&
    expandedRunId !== toggledRunId &&
    expandedRunId !== linkedRunId
  ) {
    setLinkedRunId(expandedRunId);
  }
  const isUnlisted =
    linkedRunId !== null &&
    type === undefined &&
    feed.isSuccess &&
    !listed.some((run) => run.id === linkedRunId);
  const { data: linked } = useGetOperationRunApiV1OperationRunsRunIdGet(
    linkedRunId ?? "",
    { query: { enabled: isUnlisted } },
  );
  const runs =
    isUnlisted && linked?.status === 200
      ? [{ ...linked.data, issue_count: linked.data.issues.length }, ...listed]
      : listed;

  return (
    <div>
      <title>Activity — Mixd</title>
      <PageHeader
        title="Activity"
        description="Every import, sync, enrichment and workflow run, newest first. Open a row to see its counts and the items it couldn't process."
        action={
          <Select
            value={type ?? ALL_TYPES}
            onValueChange={(value) =>
              setFilter("type", value === ALL_TYPES ? null : value)
            }
          >
            <SelectTrigger aria-label="Filter by type" className="w-44">
              <SelectValue />
            </SelectTrigger>
            <SelectContent position="popper" align="end">
              <SelectItem value={ALL_TYPES}>All types</SelectItem>
              {Object.entries(OPERATION_GROUP_LABELS).map(([group, label]) => (
                <SelectItem key={group} value={group}>
                  {label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        }
      />

      <QueryStates
        loading={feed.isPending}
        isError={feed.isLoadingError}
        errorHeading="Couldn't load activity"
        errorDescription="Refresh the page or check your connection."
        skeleton={
          <BlocksSkeleton count={4} className="h-16 w-full rounded-lg" />
        }
        isEmpty={runs.length === 0}
        empty={
          type ? (
            <EmptyState
              heading="No activity of this type"
              description={`Nothing under ${OPERATION_GROUP_LABELS[type]} has run yet.`}
              action={
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => setFilter("type", null)}
                >
                  Show all types
                </Button>
              }
            />
          ) : (
            <EmptyState
              heading="No activity yet"
              description="Start an import from Settings → Sync, or run a workflow, and it shows here."
            />
          )
        }
      >
        <div className="overflow-hidden rounded-lg border border-border bg-surface-elevated shadow-elevated">
          <ul className="divide-y divide-border">
            {runs.map((run) => (
              <li key={run.id}>
                <RunRow
                  run={run}
                  expanded={expandedRunId === run.id}
                  onToggle={() => {
                    setToggledRunId(run.id);
                    setFilter("run", expandedRunId === run.id ? null : run.id);
                  }}
                />
              </li>
            ))}
          </ul>
        </div>
      </QueryStates>

      {feed.hasNextPage && (
        <div className="mt-6 flex justify-center">
          <Button
            variant="outline"
            size="sm"
            disabled={feed.isFetchingNextPage}
            onClick={() => void feed.fetchNextPage()}
          >
            {feed.isFetchingNextPage ? "Loading more…" : "Load more"}
          </Button>
        </div>
      )}
    </div>
  );
}
