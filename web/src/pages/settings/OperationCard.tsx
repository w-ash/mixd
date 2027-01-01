import { AlertTriangle } from "lucide-react";
import type React from "react";
import { useState } from "react";
import {
  useGetConnectorPlayPollingApiV1ConnectorsServicePlayPollingGet,
  useSetConnectorPlayPollingApiV1ConnectorsServicePlayPollingPut,
} from "#/api/generated/connectors/connectors";
import type {
  CheckpointStatusSchema,
  ScheduleUpsertRequest,
  SyncTargetSchema,
} from "#/api/generated/model";
import { STALE } from "#/api/query-client";
import { ConfirmationDialog } from "#/components/shared/ConfirmationDialog";
import { ConnectorIcon } from "#/components/shared/ConnectorIcon";
import { OperationProgress } from "#/components/shared/OperationProgress";
import { ScheduleCard } from "#/components/shared/ScheduleCard";
import { Button } from "#/components/ui/button";
import { Switch } from "#/components/ui/switch";
import type { OperationProgress as OperationProgressState } from "#/hooks/useOperationProgress";
import { useOperationProgress } from "#/hooks/useOperationProgress";
import { useRunCompletedToast } from "#/hooks/useRunCompletedToast";
import { useSyncScheduleController } from "#/hooks/useScheduleController";
import { getConnectorLabel } from "#/lib/connector-brand";
import { formatDateTime } from "#/lib/format";
import { describeMinutes } from "#/lib/schedule";
import { syncTargetBlock } from "#/lib/sync-target";
import { cn } from "#/lib/utils";
import {
  describeExport,
  describeWaitingLikes,
  NOT_COUNTED,
  waitingLikes,
} from "#/pages/settings/ExportLikesDialog";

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
  checkpoint,
}: {
  target: SyncTargetSchema;
  checkpoint: CheckpointStatusSchema | undefined;
}) {
  if (target.self_managed) {
    // The play-polling endpoints are keyed by connector-registry service.
    return <PlayPollingField service={target.service} />;
  }
  return <UserScheduleField target={target} checkpoint={checkpoint} />;
}

function UserScheduleField({
  target,
  checkpoint,
}: {
  target: SyncTargetSchema;
  checkpoint: CheckpointStatusSchema | undefined;
}) {
  const controller = useSyncScheduleController(target.id);
  const [isAdding, setIsAdding] = useState(false);
  // What the user asked for, until they confirm it.
  const [asked, setAsked] = useState<{ save: () => void } | null>(null);
  const waiting = waitingLikes(checkpoint);
  // A schedule that starts changes likes at the service with nobody watching.
  const guarded =
    target.kind === "likes_export"
      ? {
          ...controller,
          onSave: (request: ScheduleUpsertRequest) =>
            controller.schedule
              ? controller.onSave(request)
              : setAsked({ save: () => controller.onSave(request) }),
          onToggle: (enabled: boolean) =>
            enabled
              ? setAsked({ save: () => controller.onToggle(true) })
              : controller.onToggle(false),
        }
      : controller;
  const { schedule, isLoading } = controller;
  return (
    <div className="mt-3 border-t border-border-muted pt-3">
      <div className="flex min-h-8 items-center justify-between gap-3">
        <p className="font-display text-xs text-text-muted">
          Automatic sync
          {!schedule && !isLoading && ": off"}
        </p>
        {!schedule && !isLoading && (
          <Button
            variant="outline"
            size="sm"
            className="mobile-tap-area"
            aria-expanded={isAdding}
            onClick={() => setIsAdding(!isAdding)}
          >
            {isAdding ? "Cancel" : "Set a schedule"}
          </Button>
        )}
      </div>
      {(schedule || isAdding) && (
        <div className="mt-2">
          <ScheduleCard
            {...guarded}
            onRemove={() => {
              setIsAdding(false);
              controller.onRemove();
            }}
          />
        </div>
      )}
      <ConfirmationDialog
        open={asked !== null}
        onOpenChange={(open) => !open && setAsked(null)}
        title={`Schedule ${target.label}`}
        description={describeExport(target)}
        confirmLabel="Save schedule"
        disabled={waiting === null}
        onConfirm={() => {
          asked?.save();
          setAsked(null);
        }}
      >
        <p className="text-sm text-text">
          {waiting
            ? `Now: ${describeWaitingLikes(waiting)}. The schedule does all that waits, over several runs if there is much, and then follows each change of your ratings.`
            : NOT_COUNTED}
        </p>
      </ConfirmationDialog>
    </div>
  );
}

interface OperationPanelProps {
  connector: string;
  heading: React.ReactNode;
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

/** A piece of background work on a card of its own. */
export function OperationCard({
  title,
  ...panel
}: Omit<OperationPanelProps, "heading"> & { title: string }) {
  return (
    <div className="rounded-xl border border-border bg-surface-elevated shadow-elevated p-5">
      <OperationPanel
        {...panel}
        heading={
          <div className="flex items-center gap-2">
            <ConnectorIcon name={panel.connector} labelHidden />
            <h3 className="font-display text-base font-semibold">{title}</h3>
          </div>
        }
      />
    </div>
  );
}

/** A piece of background work: what it does, its button, progress and schedule. */
export function OperationPanel({
  connector,
  heading,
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
}: OperationPanelProps) {
  const { progress, isActive } = useOperationProgress(operationId);
  const blocked = target ? syncTargetBlock(target, triggerLabel) : null;

  useRunCompletedToast({ operationId, runId, progress, operationType });

  return (
    <>
      <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
        <div className="min-w-0">
          {heading}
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

      {target && <SyncScheduleField target={target} checkpoint={checkpoint} />}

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
    </>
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
