import { type ReactNode, useId } from "react";

import { formatCount } from "#/lib/format";
import { cn } from "#/lib/utils";

interface SegmentedOption<T extends string> {
  value: T;
  label: string;
  /** Decorative, before the label. */
  icon?: ReactNode;
  /** How many items the option holds. */
  count?: number;
}

interface SegmentedControlProps<T extends string> {
  /** Names the group for a screen reader. */
  label: string;
  options: readonly SegmentedOption<T>[];
  /** Undefined when no choice is known. */
  value: T | undefined;
  onValueChange: (value: T) => void;
  /** Why the choice can't change now. Show it beside the control as well. */
  disabledReason?: string;
  /** `default` lines up with an input, `sm` with a small button. */
  size?: "sm" | "default";
  className?: string;
}

/**
 * One choice of a few, all visible. Built on native radio buttons, so the arrow
 * keys move the choice and Tab reaches the group once.
 */
export function SegmentedControl<T extends string>({
  label,
  options,
  value,
  onValueChange,
  disabledReason,
  size = "default",
  className,
}: SegmentedControlProps<T>) {
  const name = useId();

  return (
    <fieldset
      disabled={disabledReason !== undefined}
      aria-description={disabledReason}
      className={cn(
        "inline-flex shrink-0 rounded-md border border-border-muted bg-surface-sunken p-0.5 font-display text-sm font-medium disabled:pointer-events-none disabled:opacity-50",
        size === "sm" ? "h-8" : "h-9",
        className,
      )}
    >
      <legend className="sr-only">{label}</legend>
      {options.map((option) => (
        <label
          key={option.value}
          className={cn(
            "mobile-tap-area flex flex-1 cursor-pointer items-center justify-center gap-1.5 rounded-sm border border-transparent whitespace-nowrap text-text-muted transition-colors",
            "hover:text-text has-checked:border-border has-checked:bg-surface-elevated has-checked:text-primary",
            "has-focus-visible:z-10 has-focus-visible:ring-2 has-focus-visible:ring-ring",
            size === "sm" ? "px-2.5" : "px-3",
          )}
        >
          <input
            type="radio"
            name={name}
            value={option.value}
            checked={option.value === value}
            onChange={() => onValueChange(option.value)}
            className="sr-only"
          />
          {option.icon}
          {option.label}{" "}
          {option.count !== undefined && (
            <span className="text-text-muted tabular-nums">
              {formatCount(option.count)}
            </span>
          )}
        </label>
      ))}
    </fieldset>
  );
}
