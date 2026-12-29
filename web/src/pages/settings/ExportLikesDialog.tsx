import { useId, useState } from "react";

import type {
  CheckpointStatusSchema,
  SyncTargetSchema,
} from "#/api/generated/model";
import { ConfirmationDialog } from "#/components/shared/ConfirmationDialog";
import { Input } from "#/components/ui/input";
import { formatCount } from "#/lib/format";
import { pluralSuffix } from "#/lib/pluralize";

/** An export that does more than change likes says so, and asks before it starts. */
export function asksBeforeExport(target: SyncTargetSchema) {
  return target.kind === "likes_export" && target.note !== null;
}

/** The likes that the next export sends, and the ones it takes back. */
export function waitingLikes(checkpoint: CheckpointStatusSchema | undefined) {
  return {
    toSend: checkpoint?.unsent_count ?? 0,
    toTakeBack: checkpoint?.to_take_back_count ?? 0,
  };
}

const likes = (count: number) =>
  `${formatCount(count)} like${pluralSuffix(count)}`;

/** "312 likes to send, 4 to take back". */
export function describeWaitingLikes(
  checkpoint: CheckpointStatusSchema | undefined,
): string {
  const { toSend, toTakeBack } = waitingLikes(checkpoint);
  if (toTakeBack === 0) {
    return toSend === 0 ? "No likes to send" : `${likes(toSend)} to send`;
  }
  return toSend === 0
    ? `${likes(toTakeBack)} to take back`
    : `${likes(toSend)} to send, ${formatCount(toTakeBack)} to take back`;
}

const FIRST_EXPORT = 100;

/** Says what the export takes back, and asks how many of the waiting likes to send. */
export function ExportLikesDialog({
  target,
  checkpoint,
  open,
  onOpenChange,
  onSend,
}: {
  target: SyncTargetSchema;
  checkpoint: CheckpointStatusSchema | undefined;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Gets no limit when there is nothing to send. */
  onSend: (limit?: number) => void;
}) {
  const { toSend, toTakeBack } = waitingLikes(checkpoint);
  const [typed, setTyped] = useState<string | null>(null);
  const field = useId();
  const value = typed ?? String(Math.min(FIRST_EXPORT, toSend));
  const limit = Number(value);
  const sends = toSend > 0;
  const isValid =
    !sends || (Number.isInteger(limit) && limit >= 1 && limit <= toSend);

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
      description={target.note ?? undefined}
      confirmLabel={actions.charAt(0).toUpperCase() + actions.slice(1)}
      disabled={!isValid}
      onConfirm={() => {
        onSend(sends ? limit : undefined);
        close(false);
      }}
    >
      <p className="font-mono text-sm text-text">
        {describeWaitingLikes(checkpoint)}
      </p>
      {toTakeBack > 0 && (
        <p className="mt-1 text-sm text-text-muted">
          {toTakeBack === 1
            ? "You rated that song lower since, so its like goes."
            : "You rated those songs lower since, so their likes go."}
        </p>
      )}
      {sends && (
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
            min={1}
            max={toSend}
            value={value}
            aria-invalid={!isValid}
            onChange={(event) => setTyped(event.target.value)}
            className="h-11 font-mono"
          />
        </>
      )}
    </ConfirmationDialog>
  );
}
