import { Loader2 } from "lucide-react";
import type { ComponentProps, MouseEvent } from "react";

import { Button } from "#/components/ui/button";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "#/components/ui/tooltip";
import { cn } from "#/lib/utils";

import { useDisabledReason } from "./use-disabled-reason";

interface IconButtonProps
  extends Omit<
    ComponentProps<typeof Button>,
    "aria-label" | "aria-describedby" | "title" | "size"
  > {
  /** The accessible name, and the first line of the tooltip. */
  label: string;
  /** More words under the label, read as the button's description. */
  tooltip?: string;
  /** Where the tooltip opens. Beside a button in a list row, it leaves the next row's button free. */
  tooltipSide?: ComponentProps<typeof TooltipContent>["side"];
  size?: "icon-xs" | "icon-sm" | "icon" | "icon-lg";
  /** Show a spinner for the icon and ignore clicks. Has no effect with `asChild`. */
  pending?: boolean;
  /**
   * Why the button can't work now. It keeps its place and the keyboard's focus,
   * does nothing, and tells the reason to a pointer, the keyboard, and a tap.
   */
  disabledReason?: string;
}

/** Radix describes a trigger by its tooltip, even when that only repeats the name. */
function TriggerButton({
  isDescribed,
  "aria-describedby": describedBy,
  ...props
}: ComponentProps<typeof Button> & { isDescribed: boolean }) {
  return (
    <Button aria-describedby={isDescribed ? describedBy : undefined} {...props} />
  );
}

/**
 * Button that shows only an icon. The label is always available: to a pointer
 * and the keyboard as a tooltip, to a screen reader as the name.
 *
 * To render a link, pass `asChild` with the link around the icon, as on `Button`.
 */
export function IconButton({
  label,
  disabledReason,
  tooltip = disabledReason,
  tooltipSide,
  pending = false,
  asChild = false,
  variant = "ghost",
  size = "icon-sm",
  className,
  onClick,
  onKeyDown,
  children,
  ...props
}: IconButtonProps) {
  const disabled = useDisabledReason(disabledReason);
  const ignoreClick = (event: MouseEvent) => event.preventDefault();

  return (
    <Tooltip {...disabled.tooltip}>
      <TooltipTrigger asChild>
        <TriggerButton
          isDescribed={tooltip !== undefined}
          type={asChild ? undefined : "button"}
          asChild={asChild}
          variant={variant}
          size={size}
          aria-label={label}
          aria-busy={pending || undefined}
          {...disabled.aria}
          aria-disabled={pending || disabled.isDisabled || undefined}
          onClick={disabled.explain ?? (pending ? ignoreClick : onClick)}
          onKeyDown={(event) => {
            // The hint has served, and would cover what the key changes.
            disabled.tooltip.onOpenChange(false);
            onKeyDown?.(event);
          }}
          className={cn(
            "mobile-tap-area",
            disabled.isDisabled && "opacity-50 active:scale-100",
            className,
          )}
          {...props}
        >
          {pending && !asChild ? (
            <Loader2 className="animate-spin" />
          ) : (
            children
          )}
        </TriggerButton>
      </TooltipTrigger>
      <TooltipContent side={tooltipSide} aria-label={tooltip}>
        {label}
        {tooltip && <span className="block text-text-muted">{tooltip}</span>}
      </TooltipContent>
    </Tooltip>
  );
}
