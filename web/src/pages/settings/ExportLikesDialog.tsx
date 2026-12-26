import { useId, useState } from "react";

import type { SyncTargetSchema } from "#/api/generated/model";
import { ConfirmationDialog } from "#/components/shared/ConfirmationDialog";
import { Input } from "#/components/ui/input";
import { formatCount } from "#/lib/format";
import { pluralSuffix } from "#/lib/pluralize";

/** An export that does more than send likes says so, and asks before it starts. */
export function asksBeforeExport(target: SyncTargetSchema) {
  return target.kind === "likes_export" && target.note !== null;
}

export function LikesWaiting({ count }: { count: number }) {
  return (
    <span className="font-mono">
      {formatCount(count)} like{pluralSuffix(count)} wait
      {count === 1 ? "s" : ""}.
    </span>
  );
}

const FIRST_EXPORT = 100;

/** Asks how many of the waiting likes to send. */
export function ExportLikesDialog({
  target,
  waiting,
  open,
  onOpenChange,
  onSend,
}: {
  target: SyncTargetSchema;
  waiting: number;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSend: (limit: number) => void;
}) {
  const [typed, setTyped] = useState<string | null>(null);
  const field = useId();
  const value = typed ?? String(Math.min(FIRST_EXPORT, waiting));
  const limit = Number(value);
  const isValid = Number.isInteger(limit) && limit >= 1 && limit <= waiting;

  const close = (next: boolean) => {
    onOpenChange(next);
    setTyped(null);
  };
  return (
    <ConfirmationDialog
      open={open}
      onOpenChange={close}
      title={target.label}
      description={target.note ?? undefined}
      confirmLabel={
        isValid
          ? `Send ${formatCount(limit)} like${pluralSuffix(limit)}`
          : "Send likes"
      }
      disabled={!isValid}
      onConfirm={() => {
        onSend(limit);
        close(false);
      }}
    >
      <p className="mb-4 text-sm text-text">
        <LikesWaiting count={waiting} />
      </p>
      <label
        htmlFor={field}
        className="mb-2 block font-display text-sm text-text-muted"
      >
        How many to send now
      </label>
      <Input
        id={field}
        type="number"
        inputMode="numeric"
        min={1}
        max={waiting}
        value={value}
        aria-invalid={!isValid}
        onChange={(event) => setTyped(event.target.value)}
        className="h-11 font-mono"
      />
    </ConfirmationDialog>
  );
}
