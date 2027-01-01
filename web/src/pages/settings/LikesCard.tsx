import { ArrowDownLeft, ArrowUpRight } from "lucide-react";
import { useId, useState } from "react";

import type {
  CheckpointStatusSchema,
  LikeMeans,
  SyncTargetSchema,
} from "#/api/generated/model";
import {
  useGetSettingsApiV1SettingsGet,
  usePatchSettingsApiV1SettingsPatch,
} from "#/api/generated/settings/settings";
import { ConnectorIcon } from "#/components/shared/ConnectorIcon";
import { PreferenceBadge } from "#/components/shared/PreferenceToggle";
import { SegmentedControl } from "#/components/ui/segmented-control";
import { Switch } from "#/components/ui/switch";
import { getConnectorLabel } from "#/lib/connector-brand";
import { formatCount } from "#/lib/format";
import { pluralSuffix } from "#/lib/pluralize";
import {
  describeWaitingLikes,
  ExportLikesDialog,
  NOT_COUNTED,
  waitingLikes,
} from "#/pages/settings/ExportLikesDialog";
import { OperationPanel } from "#/pages/settings/OperationCard";
import { useSyncPanel } from "#/pages/settings/useSyncPanel";

const CHOICES = [
  {
    value: "yah",
    label: "Yah",
    icon: <PreferenceBadge state="yah" decorative />,
  },
  {
    value: "star",
    label: "Star",
    icon: <PreferenceBadge state="star" decorative />,
  },
] as const satisfies { value: LikeMeans; label: string; icon: unknown }[];

/** What each direction does, by what a like means on the service. */
const DIRECTION_COPY: Record<
  "likes" | "likes_export",
  Record<LikeMeans, (service: string) => string>
> = {
  likes: {
    yah: (service) =>
      `A new like on ${service} makes the song at least a Yah here.`,
    star: (service) => `A new like on ${service} makes the song a Star here.`,
  },
  likes_export: {
    yah: (service) =>
      `Your Yahs and Stars get a like on ${service}. Rate one lower, and the like goes.`,
    star: (service) =>
      `Your Stars get a like on ${service}. Rate one lower, or any song Nah or Skip, and the like goes.`,
  },
};

/** What a like means on the service, and how to change it. */
function useLikeMeans(service: string) {
  const { data, isLoadingError } = useGetSettingsApiV1SettingsGet();
  const patch = usePatchSettingsApiV1SettingsPatch({
    mutation: {
      // The choice shows at once, and stays until the saved one is here.
      meta: {
        errorLabel: "Couldn't save the setting",
        awaitInvalidation: true,
      },
    },
  });
  const saved =
    data?.status === 200 ? data.data.like_means?.[service] : undefined;
  const pending = patch.isPending
    ? patch.variables.data.like_means?.[service]
    : undefined;
  return {
    means: pending ?? saved,
    isLoadingError,
    save: (next: LikeMeans) =>
      patch.mutate({ data: { like_means: { [service]: next } } }),
  };
}

interface LikesSyncProps {
  target: SyncTargetSchema;
  checkpoint: CheckpointStatusSchema | undefined;
  /** What a like means on the service, once it is known. */
  means: LikeMeans | undefined;
}

function DirectionTitle({
  id,
  icon: Icon,
  children,
}: {
  id: string;
  icon: typeof ArrowUpRight;
  children: string;
}) {
  return (
    <div className="flex items-center gap-2">
      <Icon className="size-4 shrink-0 text-text-faint" aria-hidden="true" />
      <h4 id={id} className="font-display text-sm font-medium text-text">
        {children}
      </h4>
    </div>
  );
}

const DIRECTION = "border-t border-border-muted p-5";

/** The service's likes into mixd. */
function LikesImport({ target, checkpoint, means }: LikesSyncProps) {
  const [startAgain, setStartAgain] = useState(false);
  const { operation, panel } = useSyncPanel(target, checkpoint);
  const title = useId();
  const service = getConnectorLabel(target.service);

  return (
    <section aria-labelledby={title} className={DIRECTION}>
      <OperationPanel
        {...panel}
        description={
          means ? DIRECTION_COPY.likes[means](service) : panel.description
        }
        heading={
          <DirectionTitle id={title} icon={ArrowDownLeft}>
            {`Likes from ${service}`}
          </DirectionTitle>
        }
        onTrigger={() =>
          operation.trigger(
            { target: target.id, data: startAgain ? { force: true } : {} },
            () => setStartAgain(false),
          )
        }
      >
        {checkpoint && (
          <LikesProgress service={target.service} checkpoint={checkpoint} />
        )}
        {checkpoint && (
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
      </OperationPanel>
    </section>
  );
}

/** How many likes mixd has on record for the service, once an import has run. They can
 * be more than it has now: mixd keeps those that it sent or that the user took back. */
function LikesProgress({
  service,
  checkpoint,
}: {
  service: string;
  checkpoint: CheckpointStatusSchema;
}) {
  const { local_count: here, remote_total: there } = checkpoint;
  if (here == null) return null;
  const onRecord = `${formatCount(here)} like${pluralSuffix(here)} on record`;
  const hasGap = there != null && here < there * 0.95;
  return (
    <p className="font-mono text-xs text-text-muted">
      {hasGap
        ? `${onRecord}, ${formatCount(there)} on ${getConnectorLabel(service)}`
        : onRecord}
    </p>
  );
}

/** The user's ratings out to the service. */
function LikesExport({
  target,
  checkpoint,
  means,
  isCounting,
}: LikesSyncProps & {
  /** True until the checkpoints have loaded, or failed to. */
  isCounting: boolean;
}) {
  const [isAsking, setIsAsking] = useState(false);
  const { operation, panel } = useSyncPanel(target, checkpoint);
  const title = useId();
  const waiting = waitingLikes(checkpoint);

  return (
    <section aria-labelledby={title} className={DIRECTION}>
      <OperationPanel
        {...panel}
        description={
          means
            ? DIRECTION_COPY.likes_export[means](
                getConnectorLabel(target.service),
              )
            : panel.description
        }
        heading={
          <DirectionTitle id={title} icon={ArrowUpRight}>
            {target.label}
          </DirectionTitle>
        }
        onTrigger={() => setIsAsking(true)}
        triggerDisabled={!waiting || waiting.toSend + waiting.toTakeBack === 0}
      >
        {!isCounting &&
          (waiting ? (
            <p className="font-mono text-xs text-text-muted">
              {describeWaitingLikes(waiting)}
            </p>
          ) : (
            <p className="text-xs text-status-expired">{NOT_COUNTED}</p>
          ))}
        {target.note && (
          <p className="mt-2 text-xs text-text-faint">{target.note}</p>
        )}
        {waiting && (
          <ExportLikesDialog
            target={target}
            waiting={waiting}
            open={isAsking}
            onOpenChange={setIsAsking}
            onSend={(limit) =>
              operation.trigger({ target: target.id, data: { limit } })
            }
          />
        )}
      </OperationPanel>
    </section>
  );
}

/** One service: what a like means there, and the two syncs that follow it. */
export function LikesCard({
  service,
  targets,
  checkpoints,
}: {
  service: string;
  /** The syncs of likes that the service has: in, out, or both. */
  targets: SyncTargetSchema[];
  /** Undefined while they load. */
  checkpoints: CheckpointStatusSchema[] | undefined;
}) {
  const { means, isLoadingError, save } = useLikeMeans(service);
  const label = getConnectorLabel(service);
  const question = `A like on ${label} means`;
  const failure = isLoadingError
    ? "Couldn't load what a like means. Reload the page to change it."
    : undefined;
  const propsOf = (kind: "likes" | "likes_export") => {
    const target = targets.find((t) => t.kind === kind);
    return (
      target && {
        target,
        means,
        checkpoint: checkpoints?.find((c) => c.target === target.id),
      }
    );
  };
  const incoming = propsOf("likes");
  const outgoing = propsOf("likes_export");

  return (
    <section
      aria-label={`${label} likes`}
      className="rounded-xl border border-border bg-surface-elevated shadow-elevated"
    >
      <div className="p-5">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-center gap-2">
            <ConnectorIcon name={service} labelHidden />
            <h3 className="font-display text-base font-semibold">{question}</h3>
          </div>
          <SegmentedControl
            label={question}
            options={CHOICES}
            value={means}
            onValueChange={save}
            disabledReason={failure}
            className="flex w-full sm:w-56"
          />
        </div>
        {failure && (
          <p className="mt-2 text-xs text-status-expired">{failure}</p>
        )}
      </div>
      {incoming && <LikesImport {...incoming} />}
      {outgoing && (
        <LikesExport {...outgoing} isCounting={checkpoints === undefined} />
      )}
    </section>
  );
}
