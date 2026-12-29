import { AlertTriangle } from "lucide-react";
import type React from "react";
import { useEffect, useState } from "react";
import {
  useCancelSpotifyHistoryQueueApiV1ImportsSpotifyHistoryQueueDelete,
  useGetCheckpointsApiV1ImportsCheckpointsGet,
  useGetSpotifyHistoryQueueApiV1ImportsSpotifyHistoryQueueGet,
  useImportSpotifyHistoryApiV1ImportsSpotifyHistoryPost,
} from "#/api/generated/imports/imports";
import type {
  CheckpointStatusSchema,
  SyncKind,
  SyncTargetSchema,
} from "#/api/generated/model";
import {
  useListSyncTargetsApiV1SyncTargetsGet,
  useRunSyncTargetApiV1SyncTargetsTargetRunPost,
} from "#/api/generated/sync/sync";
import { STALE } from "#/api/query-client";
import { PageHeader } from "#/components/layout/PageHeader";
import { FileUpload } from "#/components/shared/FileUpload";
import { QueryStates } from "#/components/shared/QueryStates";
import { SectionHeader } from "#/components/shared/SectionHeader";
import { BlocksSkeleton } from "#/components/shared/skeletons";
import { SegmentedControl } from "#/components/ui/segmented-control";
import { Switch } from "#/components/ui/switch";
import { useImportOperation } from "#/hooks/useImportOperation";
import { getConnectorLabel } from "#/lib/connector-brand";
import { formatCount } from "#/lib/format";
import { isSettled } from "#/lib/import-queue";
import { claimRunToast } from "#/lib/operation-toast-ledger";
import { pluralSuffix } from "#/lib/pluralize";
import { IMPORT_MODE_COPY, SYNC_KIND_COPY } from "#/lib/sync-target";
import { toasts } from "#/lib/toasts";
import {
  describeWaitingLikes,
  ExportLikesDialog,
  NOT_COUNTED,
  waitingLikes,
} from "#/pages/settings/ExportLikesDialog";
import { ImportQueueManifest } from "#/pages/settings/ImportQueueManifest";
import { LikesFromField } from "#/pages/settings/LikesFromField";
import { OperationCard } from "#/pages/settings/OperationCard";
import { PlaylistRulesSection } from "#/pages/settings/PlaylistRulesSection";

// ─── Import Operations ──────────────────────────────────────────

/** One card for any sync: what it moves and how comes from the server's list. */
function SyncTargetCard({
  target,
  checkpoint,
  isCounting,
}: {
  target: SyncTargetSchema;
  checkpoint: CheckpointStatusSchema | undefined;
  /** True until the checkpoints have loaded, or failed to. */
  isCounting: boolean;
}) {
  const [mode, setMode] = useState(target.modes[0]);
  const [startAgain, setStartAgain] = useState(false);
  const operation = useImportOperation(
    useRunSyncTargetApiV1SyncTargetsTargetRunPost(),
    target.label,
  );
  const [isAsking, setIsAsking] = useState(false);
  const copy = SYNC_KIND_COPY[target.kind];
  const isExport = target.kind === "likes_export";
  const waiting = waitingLikes(checkpoint);
  const start = (limit?: number) =>
    operation.trigger(
      {
        target: target.id,
        data: {
          ...(mode && { mode }),
          ...(startAgain && { force: true }),
          ...(limit !== undefined && { limit }),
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
      onTrigger={() => (isExport ? setIsAsking(true) : start())}
      triggerDisabled={
        isExport && (!waiting || waiting.toSend + waiting.toTakeBack === 0)
      }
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
      {isExport && <LikesFromField service={target.service} />}
      {isExport &&
        !isCounting &&
        (waiting ? (
          <p className="mt-2 font-mono text-xs text-text-muted">
            {describeWaitingLikes(waiting)}
          </p>
        ) : (
          <p className="mt-2 text-xs text-status-expired">{NOT_COUNTED}</p>
        ))}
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
      {isExport && waiting && (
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
  /** Undefined while they load. */
  checkpoints: CheckpointStatusSchema[] | undefined;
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
              checkpoint={checkpoints?.find((cp) => cp.target === target.id)}
              isCounting={checkpoints === undefined}
            />
          </div>
        ))}
      {children}
    </div>
  );
}

export function Sync() {
  const {
    data: checkpointData,
    isPending: areCheckpointsPending,
    isLoadingError: checkpointsFailed,
  } = useGetCheckpointsApiV1ImportsCheckpointsGet();
  const loadedCheckpoints =
    checkpointData?.status === 200 ? checkpointData.data : [];
  const checkpoints = areCheckpointsPending ? undefined : loadedCheckpoints;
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
              title="Likes Become Ratings"
              description="A new like on a service makes the song at least a Yah here. It never lowers a Star."
            />
            <SyncCards
              kinds={["likes"]}
              targets={targets}
              checkpoints={checkpoints}
            />
          </section>

          <PlaylistRulesSection
            targets={targets}
            checkpoints={loadedCheckpoints}
          />

          <section className="space-y-3">
            <SectionHeader
              title="Ratings Become Likes"
              description="Choose from which rating mixd likes a song on each service. A new choice sends more or fewer likes, and takes none back."
            />
            <SyncCards
              kinds={["likes_export"]}
              targets={targets}
              checkpoints={checkpoints}
            />
          </section>
        </div>
      </QueryStates>
    </div>
  );
}
