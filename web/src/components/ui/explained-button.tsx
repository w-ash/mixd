import type { ComponentProps } from "react";

import { Button } from "#/components/ui/button";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "#/components/ui/tooltip";
import { cn } from "#/lib/utils";

import { useDisabledReason } from "./use-disabled-reason";

interface ExplainedButtonProps
  extends Omit<ComponentProps<typeof Button>, "asChild"> {
  /** Why the button can't work now. It works as on `IconButton`. */
  disabledReason: string | undefined;
}

/** A button with a text label that says why it can't work. */
export function ExplainedButton({
  disabledReason,
  className,
  onClick,
  ...props
}: ExplainedButtonProps) {
  const { isDisabled, tooltip, explain, aria } =
    useDisabledReason(disabledReason);

  return (
    <Tooltip {...tooltip} open={isDisabled && tooltip.open}>
      <TooltipTrigger asChild>
        <Button
          {...props}
          {...aria}
          aria-describedby={undefined}
          onClick={explain ?? onClick}
          className={cn(
            isDisabled && "opacity-50 active:scale-100",
            className,
          )}
        />
      </TooltipTrigger>
      <TooltipContent>{disabledReason}</TooltipContent>
    </Tooltip>
  );
}
