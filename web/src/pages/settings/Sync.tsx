import { AlertTriangle } from "lucide-react";
import type React from "react";
import { useEffect, useState } from "react";
import {
  useGetConnectorPlayPollingApiV1ConnectorsServicePlayPollingGet,
  useSetConnectorPlayPollingApiV1ConnectorsServicePlayPollingPut,
} from "#/api/generated/connectors/connectors";
import {
  useCancelSpotifyHistoryQueueApiV1ImportsSpotifyHistoryQueueDelete,
  useGetCheckpointsApiV1ImportsCheckpointsGet,
  useGetSpotifyHistoryQueueApiV1ImportsSpotifyHistoryQueueGet,
  useImportSpotifyHistoryApiV1ImportsSpotifyHistoryPost,
} from "#/api/generated/imports/imports";
import type {
  CheckpointStatusSchema,
  ScheduleUpsertRequest,
  SyncKind,
  SyncTargetSchema,
} from "#/api/generated/model";
import {
  useListSyncTargetsApiV1SyncTargetsGet,
  useRunSyncTargetApiV1SyncTargetsTargetRunPost,
} from "#/api/generated/sync/sync";
import { STALE } from "#/api/query-client";
import { PageHeader } from "#/components/layout/PageHeader";
import { ConfirmationDialog } from "#/components/shared/ConfirmationDialog";
import { ConnectorIcon } from "#/components/shared/ConnectorIcon";
import { FileUpload } from "#/components/shared/FileUpload";
import { OperationProgress } from "#/components/shared/OperationProgress";
import { QueryStates } from "#/components/shared/QueryStates";
import { ScheduleCard } from "#/components/shared/ScheduleCard";
import { SectionHeader } from "#/components/shared/SectionHeader";
import { BlocksSkeleton } from "#/components/shared/skeletons";
import { Button } from "#/components/ui/button";
import { SegmentedControl } from "#/components/ui/segmented-control";
import { Switch } from "#/components/ui/switch";
import { useImportOperation } from "#/hooks/useImportOperation";
import type { OperationProgress as OperationProgressState } from "#/hooks/useOperationProgress";
import { useOperationProgress } from "#/hooks/useOperationProgress";
import { useRunCompletedToast } from "#/hooks/useRunCompletedToast";
import { useSyncScheduleController } from "#/hooks/useScheduleController";
import { getConnectorLabel } from "#/lib/connector-brand";
import { formatCount, formatDateTime } from "#/lib/format";
import { isSettled } from "#/lib/import-queue";
import { claimRunToast } from "#/lib/operation-toast-ledger";
import { pluralSuffix } from "#/lib/pluralize";
import { describeMinutes } from "#/lib/schedule";
import {
  IMPORT_MODE_COPY,
  SYNC_KIND_COPY,
  syncTargetBlock,
} from "#/lib/sync-target";
import { toasts } from "#/lib/toasts";
import { cn } from "#/lib/utils";
import {
  asksBeforeExport,
  ExportLikesDialog,
  LikesWaiting,
} from "#/pages/settings/ExportLikesDialog";
import { ImportQueueManifest } from "#/pages/settings/ImportQueueManifest";

// ─── Sync targets ───────────────────────────────────────────────

/**
 * Automatic-sync control for a sync target. A file upload can't run unattended
 * and has none.
 *
 * Which control appears is the server's call, not a prop: a `self_managed`
 * target gets the read-only cadence plus toggle instead of the daily/weekly
 * picker. That is not cosmetic — there is one schedule row per (user, target),
 * and a self-managed target's interval is rewritten by the poller after every
 * poll, so saving it through the picker would overwrite the adaptive cadence
 * and switch the backoff off. The backend enforces the same rule by keeping it
 * out of the schedulable targets, which makes its upsert route 400.
 */
function SyncScheduleField({
  target,
  waiting,
}: {
  target: SyncTargetSchema;
  waiting: number;
}) {
  if (target.self_managed) {
    // The play-polling endpoints are keyed by connector-registry service.
    return <PlayPollingField service={target.service} />;
  }
  return <UserScheduleField target={target} waiting={waiting} />;
}

function UserScheduleField({
  target,
  waiting,
}: {
  target: SyncTargetSchema;
  waiting: number;
}) {
  const controller = useSyncScheduleController(target.id);
  // What the user asked for, until they confirm it.
  const [asked, setAsked] = useState<{ save: () => void } | null>(null);
  const guarded = asksBeforeExport(target)
    ? {
        ...controller,
        onSave: (request: ScheduleUpsertRequest) =>
          setAsked({ save: () => controller.onSave(request) }),
        onToggle: (enabled: boolean) =>
          enabled
            ? setAsked({ save: () => controller.onToggle(true) })
            : controller.onToggle(false),
      }
    : controller;
  return (
    <div className="mt-3 border-t border-border-muted pt-3">
      <p className="mb-2 font-display text-xs text-text-muted">
        Automatic sync
      </p>
      <ScheduleCard {...guarded} />
      <ConfirmationDialog
        open={asked !== null}
        onOpenChange={(open) => !open && setAsked(null)}
        title={`Schedule ${target.label}`}
        description={target.note ?? undefined}
        confirmLabel="Save schedule"
        onConfirm={() => {
          asked?.save();
          setAsked(null);
        }}
      >
        <p className="text-sm text-text">
          <LikesWaiting count={waiting} /> The schedule sends all of them, over
          several runs if there are many, and then each new one.
        </p>
      </ConfirmationDialog>
    </div>
  );
}

// ─── Operation Card ──────────────────────────────────────────────

interface OperationCardProps {
  connector: string;
  title: string;
  description: string;
  checkpoint: CheckpointStatusSchema | undefined;
  operationId: string | null;
  runId: string | null;
  operationType: string;
  isPending: boolean;
  onTrigger: () => void;
  triggerLabel?: string;
  /** Card-local reason the trigger can't fire (nothing selected, work already
   * in flight). Connector readiness comes from the sync target instead. */
  triggerDisabled?: boolean;
  /** The sync behind the card. When set, the card gates its trigger on the
   * target's readiness and shows an automatic-sync control; which one is the
   * server's call — see `SyncScheduleField`. */
  target?: SyncTargetSchema;
  /** Extra card body rendered above the progress bar. */
  children?: React.ReactNode;
  /** Card body needing the live progress the card is already subscribed to —
   * a second `useOperationProgress` on the same id opens a second stream. */
  renderDetail?: (progress: OperationProgressState | null) => React.ReactNode;
  /** Suppress the card's own bar when the detail renders one for the same work. */
  hideProgressBar?: boolean;
}

function OperationCard({
  connector,
  title,
  description,
  checkpoint,
  operationId,
  runId,
  operationType,
  isPending,
  onTrigger,
  triggerLabel = "Import",
  triggerDisabled,
  target,
  children,
  renderDetail,
  hideProgressBar = false,
}: OperationCardProps) {
  const { progress, isActive } = useOperationProgress(operationId);
  const blocked = target ? syncTargetBlock(target, triggerLabel) : null;

  useRunCompletedToast({ operationId, runId, progress, operationType });

  return (
    <div className="rounded-xl border border-border bg-surface-elevated shadow-elevated p-5">
      <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <ConnectorIcon name={connector} />
            <h3 className="font-display text-base font-semibold">{title}</h3>
          </div>
          <p className="mt-0.5 text-sm text-text-muted">{description}</p>
        </div>
        <Button
          size="sm"
          disabled={
            isPending || isActive || triggerDisabled || blocked !== null
          }
          onClick={onTrigger}
          className="self-start lg:self-auto"
        >
          {isPending ? "Starting..." : isActive ? "Running..." : triggerLabel}
        </Button>
      </div>

      {blocked && (
        <p className={cn("mt-2 text-xs", blocked.className)}>{blocked.text}</p>
      )}

      {children && <div className="mt-3">{children}</div>}

      {renderDetail?.(progress)}

      {progress && !hideProgressBar && (
        <OperationProgress progress={progress} className="mt-3" />
      )}

      {target && (
        <SyncScheduleField
          target={target}
          waiting={checkpoint?.unsent_count ?? 0}
        />
      )}

      <PollStatusLine
        service={getConnectorLabel(connector)}
        checkpoint={checkpoint}
      />

      {/* Only work that keeps a resume position has a last sync to report —
          "Never" on work that keeps none reads as a failed run. */}
      {checkpoint && (
        <p className="mt-3 text-right text-xs text-text-faint">
          Last sync:{" "}
          <span className="font-mono text-text-muted">
            {formatDateTime(checkpoint.last_sync_timestamp)}
          </span>
        </p>
      )}
    </div>
  );
}

/**
 * "Last checked" plus polling health, for channels that are polled.
 *
 * Distinct from "Last sync" below it: that is when the user last *listened*,
 * this is when mixd last *checked*. On an idle account the former ages forever
 * while the latter stays current, and only the second answers "is this working?"
 *
 * Renders nothing for checkpoints that aren't polled — most aren't, and showing
 * them an empty status would read as a fault.
 */
function PollStatusLine({
  service,
  checkpoint,
}: {
  service: string;
  checkpoint: CheckpointStatusSchema | undefined;
}) {
  if (!checkpoint?.last_polled_at && !checkpoint?.poll_health) return null;

  return (
    <div className="mt-3 space-y-1 text-right text-xs text-text-faint">
      <p>
        Last checked:{" "}
        <span className="font-mono text-text-muted">
          {formatDateTime(checkpoint.last_polled_at)}
        </span>
        {checkpoint.poll_health === "overdue" && (
          <span className="ml-2 text-status-error">Overdue</span>
        )}
        {checkpoint.poll_health === "healthy" && (
          <span className="ml-2 text-status-success">Up to date</span>
        )}
      </p>
      {checkpoint.possible_gap && (
        // A saturated window means plays may already be gone from the service,
        // where nothing can recover them. The actionable remedy is a second
        // observer, so the copy says that rather than colouring a dot.
        <p className="flex items-center justify-end gap-1 text-status-warning">
          <AlertTriangle className="h-3 w-3" aria-hidden />
          <span>
            You played more songs between two checks than {service} keeps, so
            some may be missing. Connect Last.fm so nothing is missed.
          </span>
        </p>
      )}
    </div>
  );
}

/**
 * Read-only cadence plus an on/off switch for a self-managed poll schedule.
 *
 * Deliberately not the shared `SchedulePicker` — see `SyncScheduleField`, which
 * decides from the server's `self_managed` flag which of the two a target gets.
 */
function PlayPollingField({ service }: { service: string }) {
  const { data, isLoading } =
    useGetConnectorPlayPollingApiV1ConnectorsServicePlayPollingGet(service, {
      query: { staleTime: STALE.SLOW, retry: false },
    });
  const state = data?.status === 200 ? data.data : null;

  const toggle = useSetConnectorPlayPollingApiV1ConnectorsServicePlayPollingPut(
    {
      mutation: {
        meta: { errorLabel: "Failed to update automatic sync" },
      },
    },
  );

  if (isLoading) return null;

  const enabled = state?.enabled ?? false;
  return (
    <div className="mt-3 border-t border-border-muted pt-3">
      <div className="flex items-center justify-between gap-3">
        <div>
          <p className="font-display text-xs text-text-muted">Automatic sync</p>
          <p className="mt-0.5 text-xs text-text-faint">
            {enabled && state?.interval_minutes
              ? `Every ${describeMinutes(state.interval_minutes)}`
              : "Off"}
          </p>
        </div>
        {/* Enabled whenever the connector is usable — turning polling ON is the
            whole point, and the switch must be able to create the schedule the
            first time rather than waiting for a re-auth to do it. */}
        <Switch
          checked={enabled}
          disabled={toggle.isPending}
          onCheckedChange={(next) =>
            toggle.mutate({ service, data: { enabled: next } })
          }
          aria-label="Automatic play polling"
        />
      </div>
      {enabled && (
        <p className="mt-1 text-xs text-text-faint">
          Checks more often while you're listening, less often when you're not.
        </p>
      )}
    </div>
  );
}

// ─── Import Operations ──────────────────────────────────────────

/** One card for any sync: what it moves and how comes from the server's list. */
function SyncTargetCard({
  target,
  checkpoint,
}: {
  target: SyncTargetSchema;
  checkpoint: CheckpointStatusSchema | undefined;
}) {
  const [mode, setMode] = useState(target.modes[0]);
  const [startAgain, setStartAgain] = useState(false);
  const operation = useImportOperation(
    useRunSyncTargetApiV1SyncTargetsTargetRunPost(),
    target.label,
  );
  const [isAsking, setIsAsking] = useState(false);
  const copy = SYNC_KIND_COPY[target.kind];
  const waiting = checkpoint?.unsent_count ?? 0;
  const asks = asksBeforeExport(target);
  const start = (limit?: number) =>
    operation.trigger(
      {
        target: target.id,
        data: {
          ...(mode && { mode }),
          ...(startAgain && { force: true }),
          ...(limit && { limit }),
        },
      },
      () => setStartAgain(false),
    );

  return (
    <OperationCard
      connector={target.service}
      title={target.label}
      description={copy.describe(getConnectorLabel(target.service))}
      checkpoint={checkpoint}
      operationId={operation.operationId}
      runId={operation.runId}
      operationType={`sync:${target.id}`}
      isPending={operation.isPending}
      onTrigger={() => (asks ? setIsAsking(true) : start())}
      triggerDisabled={asks && waiting === 0}
      triggerLabel={copy.action}
      target={target}
    >
      {mode && (
        <div>
          <SegmentedControl
            label="Import mode"
            options={target.modes.map((value) => ({
              value,
              label: IMPORT_MODE_COPY[value].label,
            }))}
            value={mode}
            onValueChange={setMode}
            size="sm"
            className="flex w-full"
          />
          <p className="mt-2 text-xs text-text-faint">
            {IMPORT_MODE_COPY[mode].describe}
          </p>
        </div>
      )}
      {target.kind === "likes" && checkpoint && (
        <LikesProgress checkpoint={checkpoint} />
      )}
      {checkpoint?.unsent_count != null && (
        <p className="mt-2 font-mono text-xs text-text-muted">
          {checkpoint.unsent_count === 0
            ? "No likes to send"
            : `${formatCount(checkpoint.unsent_count)} like${pluralSuffix(checkpoint.unsent_count)} to send`}
        </p>
      )}
      {target.kind === "likes" && checkpoint && (
        <label
          htmlFor={`start-again-${target.id}`}
          className="mt-2 flex items-center gap-2"
        >
          <Switch
            id={`start-again-${target.id}`}
            size="sm"
            checked={startAgain}
            onCheckedChange={setStartAgain}
          />
          <span className="font-body text-xs text-text-muted">
            Re-import entire library
          </span>
        </label>
      )}
      {target.note && (
        <p className="mt-2 text-xs text-text-faint">{target.note}</p>
      )}
      {asks && (
        <ExportLikesDialog
          target={target}
          waiting={waiting}
          open={isAsking}
          onOpenChange={setIsAsking}
          onSend={start}
        />
      )}
    </OperationCard>
  );
}

/** How many of the service's likes are here, once an import has counted them. */
function LikesProgress({ checkpoint }: { checkpoint: CheckpointStatusSchema }) {
  const { local_count: here, remote_total: there } = checkpoint;
  if (here == null) return null;
  const hasGap = there != null && here < there * 0.95;
  return (
    <p className="mt-2 font-mono text-xs text-text-muted">
      {hasGap
        ? `${formatCount(here)} of ${formatCount(there)} track${pluralSuffix(there)} imported`
        : `${formatCount(here)} track${pluralSuffix(here)} imported`}
    </p>
  );
}

function SpotifyHistoryImport() {
  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const mutation = useImportSpotifyHistoryApiV1ImportsSpotifyHistoryPost();

  // The queue lives on the server; this query is how a reloaded tab re-attaches
  // to a drain in progress. Polling while any entry is unsettled is what
  // advances the per-file chips; a drained (or absent) queue stops it.
  const { data: queueData, refetch: refetchQueue } =
    useGetSpotifyHistoryQueueApiV1ImportsSpotifyHistoryQueueGet({
      query: {
        refetchInterval: (query) => {
          const res = query.state.data;
          if (res?.status !== 200) return false;
          return res.data.queue?.entries.some((entry) => !isSettled(entry))
            ? 2000
            : false;
        },
      },
    });
  // `queue: null` is the idle answer, not a missing resource — the GET never
  // 404s, so there is no error branch to render around.
  const queue = queueData?.status === 200 ? queueData.data.queue : null;
  const entries = queue?.entries ?? [];
  const queueActive = entries.some((entry) => !isSettled(entry));

  // Each file is a real run, so the global watcher would announce all thirteen.
  // An export is one piece of work, and its result is the manifest below.
  useEffect(() => {
    for (const entry of queue?.entries ?? []) {
      if (entry.run_id != null && isSettled(entry)) claimRunToast(entry.run_id);
    }
  }, [queue]);

  const cancelMutation =
    useCancelSpotifyHistoryQueueApiV1ImportsSpotifyHistoryQueueDelete({
      mutation: {
        meta: { errorLabel: "Failed to cancel queued files" },
      },
    });

  const trigger = () => {
    if (selectedFiles.length === 0) return;
    mutation.mutate(
      { data: { files: selectedFiles } },
      {
        onSuccess: (res) => {
          if (res.status === 200) {
            setSelectedFiles([]);
            // The POST registers the queue; one refetch makes the GET the only
            // description of it the page ever reads.
            void refetchQueue();
          } else {
            toasts.message("Failed to queue Spotify history import", {
              description: `Unexpected response (${res.status})`,
            });
          }
        },
        onError: (error: unknown) => {
          toasts.error("Failed to queue Spotify history import", error);
        },
      },
    );
  };

  return (
    <OperationCard
      connector="spotify"
      title="Spotify Data Export"
      description="Upload the streaming history JSON files from your Spotify privacy data download — the whole export at once."
      // No checkpoint: a file upload has no resume position. The
      // checkpoint of the plays sync tracks the API poll cursor and is shown
      // on that card instead.
      checkpoint={undefined}
      // ONE id for the whole export: deriving it from the running file meant
      // re-attaching at every handover, attached to nothing in between. Dropped
      // once the queue settles, or the card waits forever on a retired stream
      // and refuses the next upload.
      operationId={queueActive ? (queue?.operation_id ?? null) : null}
      // The drain writes no audit row; the durable record is one per file.
      runId={null}
      operationType="import_play_file"
      isPending={mutation.isPending}
      onTrigger={trigger}
      triggerDisabled={selectedFiles.length === 0 || queueActive}
      triggerLabel={
        selectedFiles.length > 1
          ? `Import ${selectedFiles.length} files`
          : "Import"
      }
      hideProgressBar
      renderDetail={(progress) =>
        entries.length > 0 ? (
          <ImportQueueManifest
            entries={entries}
            subOperation={progress?.subOperation ?? null}
            onCancelRemaining={() => cancelMutation.mutate()}
            cancelDisabled={cancelMutation.isPending}
          />
        ) : null
      }
    >
      <FileUpload
        // Remount when a queue (re)starts: FileUpload owns its selected-file
        // display, so the parent clearing its copy after a successful upload
        // leaves stale filenames on screen otherwise.
        key={queue?.queue_id ?? "no-queue"}
        accept=".json"
        onFilesSelect={setSelectedFiles}
        disabled={mutation.isPending || queueActive}
      />
      <details className="mt-2 text-xs text-text-faint">
        <summary className="cursor-pointer hover:text-text-muted">
          How to get your data export
        </summary>
        <p className="mt-1 pl-3 border-l border-border">
          Go to spotify.com/account/privacy &rarr; Request your data &rarr;
          Upload every streaming history JSON file here in one go.
        </p>
      </details>
    </OperationCard>
  );
}

// ─── Page ───────────────────────────────────────────────────────

/** The cards of the targets that move one of `kinds`, then the page's own. */
function SyncCards({
  kinds,
  targets,
  checkpoints,
  children,
}: {
  kinds: readonly SyncKind[];
  targets: SyncTargetSchema[];
  checkpoints: CheckpointStatusSchema[];
  children?: React.ReactNode;
}) {
  return (
    <div className="space-y-3">
      {targets
        .filter((target) => kinds.includes(target.kind))
        .map((target, index) => (
          <div
            key={target.id}
            className="animate-fade-up"
            style={{ animationDelay: `${index * 75}ms` }}
          >
            <SyncTargetCard
              target={target}
              checkpoint={checkpoints.find((cp) => cp.target === target.id)}
            />
          </div>
        ))}
      {children}
    </div>
  );
}

export function Sync() {
  const { data: checkpointData, isLoadingError: checkpointsFailed } =
    useGetCheckpointsApiV1ImportsCheckpointsGet();
  const checkpoints = checkpointData?.status === 200 ? checkpointData.data : [];
  const { data, isPending, isLoadingError, error } =
    useListSyncTargetsApiV1SyncTargetsGet({
      // The route's cache tag also reads `connectors`, so a connect or disconnect
      // refetches it; between those it is static.
      query: { staleTime: STALE.STATIC },
    });
  const targets = data?.status === 200 ? data.data.data : [];

  return (
    <div>
      <title>Sync — Mixd</title>
      <PageHeader
        title="Sync"
        description="Import and sync your music data across services."
      />

      <QueryStates
        loading={isPending}
        isError={isLoadingError}
        error={error}
        errorHeading="Couldn't load your syncs"
        skeleton={<BlocksSkeleton count={5} className="h-32 rounded-xl" />}
      >
        {checkpointsFailed && (
          <div
            role="alert"
            className="mb-6 flex items-center gap-2 rounded-lg border border-status-expired/30 bg-status-expired/5 px-4 py-2.5 text-sm text-status-expired"
          >
            <AlertTriangle className="size-4 shrink-0" />
            <span>
              Couldn&apos;t load sync history. Timestamps may be unavailable.
            </span>
          </div>
        )}

        <div className="space-y-12">
          <section className="space-y-3">
            <SectionHeader
              title="Listening History"
              description="Your play counts across services — scrobbles, stream history, and data exports."
            />
            <SyncCards
              kinds={["plays"]}
              targets={targets}
              checkpoints={checkpoints}
            >
              <SpotifyHistoryImport />
            </SyncCards>
          </section>

          <section className="space-y-3">
            <SectionHeader
              title="Liked Tracks"
              description="Songs you've liked — bring them in from one service, and like them on another."
            />
            <SyncCards
              kinds={["likes", "likes_export"]}
              targets={targets}
              checkpoints={checkpoints}
            />
          </section>
        </div>
      </QueryStates>
    </div>
  );
}
