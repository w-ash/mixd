import { useId, useState } from "react";

import type {
  CheckpointStatusSchema,
  SyncTargetSchema,
} from "#/api/generated/model";
import { ConfirmationDialog } from "#/components/shared/ConfirmationDialog";
import { Input } from "#/components/ui/input";
import { getConnectorLabel } from "#/lib/connector-brand";
import { formatCount } from "#/lib/format";
import { pluralSuffix } from "#/lib/pluralize";
import { SYNC_KIND_COPY } from "#/lib/sync-target";

/** The likes that the next export sends, and the ones it takes back. */
export interface WaitingLikes {
  toSend: number;
  toTakeBack: number;
}

/** What waits for the export, or null if the counts didn't load. */
export function waitingLikes(
  checkpoint: CheckpointStatusSchema | undefined,
): WaitingLikes | null {
  const { unsent_count: toSend, to_take_back_count: toTakeBack } =
    checkpoint ?? {};
  return toSend == null || toTakeBack == null ? null : { toSend, toTakeBack };
}

export const NOT_COUNTED =
  "Couldn't count the likes to send and take back. Reload the page to update them.";

const likes = (count: number) =>
  `${formatCount(count)} like${pluralSuffix(count)}`;

/** "312 likes to send, 4 to take back". */
export function describeWaitingLikes({
  toSend,
  toTakeBack,
}: WaitingLikes): string {
  if (toTakeBack === 0) {
    return toSend === 0 ? "No likes to send" : `${likes(toSend)} to send`;
  }
  return toSend === 0
    ? `${likes(toTakeBack)} to take back`
    : `${likes(toSend)} to send, ${formatCount(toTakeBack)} to take back`;
}

/** What an export does at the service, for the question before it starts. */
export function describeExport({ service, kind, note }: SyncTargetSchema) {
  const purpose = SYNC_KIND_COPY[kind].describe(getConnectorLabel(service));
  return note ? `${purpose} ${note}` : purpose;
}

const FIRST_EXPORT = 100;

/** Says what the export takes back, and asks how many of the waiting likes to send. */
export function ExportLikesDialog({
  target,
  waiting,
  open,
  onOpenChange,
  onSend,
}: {
  target: SyncTargetSchema;
  waiting: WaitingLikes;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Gets how many likes to send. With 0 the export only takes likes back. */
  onSend: (limit: number) => void;
}) {
  const { toSend, toTakeBack } = waiting;
  const [typed, setTyped] = useState<string | null>(null);
  const field = useId();
  const hint = useId();
  const value = typed ?? String(Math.min(FIRST_EXPORT, toSend));
  const limit = value === "" ? Number.NaN : Number(value);
  const least = toTakeBack > 0 ? 0 : 1;
  const isValid =
    toSend === 0 ||
    (Number.isInteger(limit) && limit >= least && limit <= toSend);
  const sends = toSend > 0 && limit !== 0;

  const close = (next: boolean) => {
    onOpenChange(next);
    setTyped(null);
  };
  const actions = [
    ...(sends ? [isValid ? `send ${likes(limit)}` : "send likes"] : []),
    ...(toTakeBack > 0
      ? [
          sends
            ? `take back ${formatCount(toTakeBack)}`
            : `take back ${likes(toTakeBack)}`,
        ]
      : []),
  ].join(", ");

  return (
    <ConfirmationDialog
      open={open}
      onOpenChange={close}
      title={target.label}
      description={describeExport(target)}
      confirmLabel={actions.charAt(0).toUpperCase() + actions.slice(1)}
      disabled={!isValid}
      onConfirm={() => {
        onSend(sends ? limit : 0);
        close(false);
      }}
    >
      <p className="font-mono text-sm text-text">
        {describeWaitingLikes(waiting)}
      </p>
      {toTakeBack > 0 && (
        <p className="mt-1 text-sm text-text-muted">
          {toTakeBack === 1
            ? "You rated that song lower since, so its like goes."
            : "You rated those songs lower since, so their likes go."}
        </p>
      )}
      {toSend > 0 && (
        <>
          <label
            htmlFor={field}
            className="mt-4 mb-2 block font-display text-sm text-text-muted"
          >
            How many to send now
          </label>
          <Input
            id={field}
            type="number"
            inputMode="numeric"
            min={least}
            max={toSend}
            value={value}
            aria-invalid={!isValid}
            onChange={(event) => setTyped(event.target.value)}
            aria-describedby={least === 0 ? hint : undefined}
            className="h-11 font-mono"
          />
          {least === 0 && (
            <p id={hint} className="mt-1 text-xs text-text-muted">
              0 only takes likes back.
            </p>
          )}
        </>
      )}
    </ConfirmationDialog>
  );
}
