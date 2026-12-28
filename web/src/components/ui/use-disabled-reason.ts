import { type MouseEvent, useState } from "react";

/**
 * For a control that keeps its place and the keyboard's focus while it can't
 * work. A `Tooltip` tells the reason to a pointer, the keyboard, and a tap, and
 * the control itself tells it to a screen reader: under touch no tooltip opens
 * for one to find.
 */
export function useDisabledReason(reason: string | undefined) {
  const [isOpen, setIsOpen] = useState(false);
  const isDisabled = reason !== undefined;
  // Preventing the event also keeps Radix from closing the tooltip on a click.
  const explain = (event: MouseEvent) => {
    event.preventDefault();
    setIsOpen(true);
  };
  return {
    isDisabled,
    tooltip: { open: isOpen, onOpenChange: setIsOpen },
    /** Takes the place of the control's own click handler, if it can't work. */
    explain: isDisabled ? explain : undefined,
    aria: {
      "aria-disabled": isDisabled || undefined,
      "aria-description": reason,
    },
  };
}
