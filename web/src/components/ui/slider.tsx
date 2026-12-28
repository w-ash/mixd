import { Slider as SliderPrimitive } from "radix-ui";
import { type ComponentProps, type MouseEvent, useState } from "react";

import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "#/components/ui/tooltip";
import { cn } from "#/lib/utils";

interface SliderProps
  extends Omit<
    ComponentProps<typeof SliderPrimitive.Root>,
    "value" | "onValueChange" | "onValueCommit" | "defaultValue" | "disabled"
  > {
  /** The accessible name. */
  label: string;
  /** The value in words, for a screen reader. */
  valueText: string;
  value: number;
  /** Runs for each step of a drag, and for each key. */
  onValueChange: (value: number) => void;
  /** Runs at the end of a drag, and for each key. */
  onValueCommit: (value: number) => void;
  /** Why the slider can't move now. It works as on `IconButton`. */
  disabledReason?: string;
}

/** Slider for one value. */
export function Slider({
  label,
  valueText,
  value,
  onValueChange,
  onValueCommit,
  disabledReason,
  className,
  ...props
}: SliderProps) {
  const [isTooltipOpen, setIsTooltipOpen] = useState(false);
  const isDisabled = disabledReason !== undefined;
  const explain = (event: MouseEvent) => {
    event.preventDefault();
    setIsTooltipOpen(true);
  };

  return (
    <Tooltip
      open={isDisabled && isTooltipOpen}
      onOpenChange={setIsTooltipOpen}
    >
      <TooltipTrigger asChild onClick={isDisabled ? explain : undefined}>
        <SliderPrimitive.Root
          value={[value]}
          onValueChange={([next]) => !isDisabled && onValueChange(next)}
          onValueCommit={([next]) => !isDisabled && onValueCommit(next)}
          className={cn(
            "relative flex h-5 w-full touch-none items-center select-none pointer-coarse:h-8",
            isDisabled ? "opacity-50" : "cursor-pointer",
            className,
          )}
          {...props}
        >
          <SliderPrimitive.Track className="relative h-1 grow overflow-hidden rounded-full bg-border">
            <SliderPrimitive.Range className="absolute h-full bg-primary" />
          </SliderPrimitive.Track>
          <SliderPrimitive.Thumb
            aria-label={label}
            aria-valuetext={valueText}
            aria-disabled={isDisabled || undefined}
            aria-description={disabledReason}
            className="block size-3 rounded-full bg-primary outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
          />
        </SliderPrimitive.Root>
      </TooltipTrigger>
      <TooltipContent>{disabledReason}</TooltipContent>
    </Tooltip>
  );
}
