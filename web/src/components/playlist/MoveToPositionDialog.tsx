import { type FormEvent, useId, useState } from "react";

import { Button } from "#/components/ui/button";
import {
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "#/components/ui/dialog";
import { Input } from "#/components/ui/input";
import { ResponsiveDialog } from "#/components/ui/responsive-dialog";

interface MoveToPositionDialogProps {
  /** What moves, for example a track title or "3 tracks". */
  what: string;
  /** Where the first moved track is now, from 1. */
  current: number;
  /** The last position the first moved track can take. */
  last: number;
  onMove: (position: number) => void;
  onClose: () => void;
}

/** Asks for a position by number, for a move too long to drag. */
export function MoveToPositionDialog({
  what,
  current,
  last,
  onMove,
  onClose,
}: MoveToPositionDialogProps) {
  const id = useId();
  const [text, setText] = useState(String(current));
  const [isRefused, setIsRefused] = useState(false);

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    const position = Number(text);
    if (!Number.isInteger(position) || position < 1 || position > last) {
      setIsRefused(true);
      return;
    }
    onMove(position);
    onClose();
  }

  return (
    <ResponsiveDialog open onOpenChange={onClose} className="sm:max-w-sm">
      <form onSubmit={handleSubmit} noValidate>
        <DialogHeader>
          <DialogTitle>Move to position</DialogTitle>
          <DialogDescription className="line-clamp-2">{what}</DialogDescription>
        </DialogHeader>
        <div className="mt-4 space-y-2">
          <label htmlFor={id} className="text-sm font-medium text-text">
            Position
          </label>
          <Input
            id={id}
            inputMode="numeric"
            autoComplete="off"
            className="tabular-nums"
            value={text}
            onFocus={(event) => event.target.select()}
            onChange={(event) => {
              setText(event.target.value);
              setIsRefused(false);
            }}
            aria-invalid={isRefused}
            aria-describedby={`${id}-range`}
          />
          <p
            id={`${id}-range`}
            role={isRefused ? "alert" : undefined}
            className={
              isRefused ? "text-sm text-destructive" : "text-sm text-text-muted"
            }
          >
            {isRefused ? "Enter a number" : "A number"} from 1 to {last}
          </p>
        </div>
        <DialogFooter className="mt-6">
          <Button type="button" variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit">Move</Button>
        </DialogFooter>
      </form>
    </ResponsiveDialog>
  );
}
