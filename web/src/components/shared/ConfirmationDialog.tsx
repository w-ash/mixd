import { Loader2 } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "#/components/ui/button";
import {
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "#/components/ui/dialog";
import { ResponsiveDialog } from "#/components/ui/responsive-dialog";

interface ConfirmationDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: string;
  children?: ReactNode;
  confirmLabel: string;
  destructive?: boolean;
  isPending?: boolean;
  disabled?: boolean;
  /** Stays open while pending, for an action that can't be called back. */
  holdsWhilePending?: boolean;
  onConfirm: () => void;
}

/**
 * Shared confirmation dialog pattern.
 *
 * Structure: title -> affected entity preview (children) -> consequence description -> action buttons.
 * Default focus on Cancel. Destructive actions use red-tinted confirm button.
 */
export function ConfirmationDialog({
  open,
  onOpenChange,
  title,
  description,
  children,
  confirmLabel,
  destructive = false,
  isPending = false,
  disabled = false,
  holdsWhilePending = false,
  onConfirm,
}: ConfirmationDialogProps) {
  const isHeld = holdsWhilePending && isPending;
  return (
    <ResponsiveDialog
      open={open}
      onOpenChange={(next) => {
        if (!isHeld) onOpenChange(next);
      }}
    >
      <DialogHeader>
        <DialogTitle>{title}</DialogTitle>
        {description && <DialogDescription>{description}</DialogDescription>}
      </DialogHeader>

      {children && <div className="py-2">{children}</div>}

      <DialogFooter>
        <Button
          variant="outline"
          disabled={isHeld}
          onClick={() => onOpenChange(false)}
          autoFocus
        >
          Cancel
        </Button>
        <Button
          variant={destructive ? "destructive" : "default"}
          disabled={isPending || disabled}
          onClick={onConfirm}
        >
          {isPending && <Loader2 className="mr-1.5 size-3.5 animate-spin" />}
          {confirmLabel}
        </Button>
      </DialogFooter>
    </ResponsiveDialog>
  );
}
