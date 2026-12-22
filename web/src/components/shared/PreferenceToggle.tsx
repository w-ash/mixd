import { CircleCheck, CircleHelp, CircleX, Star, X } from "lucide-react";
import type { ReactNode } from "react";

import { IconButton } from "#/components/ui/icon-button";
import { cn } from "#/lib/utils";

export type PreferenceState = "hmm" | "nah" | "yah" | "star";
type NullablePreferenceState = PreferenceState | null;

const STATES: {
  value: NullablePreferenceState;
  icon: ReactNode;
  label: string;
  activeClass: string;
  /** Keeps the active color under the pointer. */
  hoverClass: string;
}[] = [
  {
    value: "hmm",
    icon: <CircleHelp className="size-3.5" />,
    label: "Hmm — need to listen",
    activeClass: "text-status-warning bg-status-warning/15",
    hoverClass:
      "hover:text-status-warning hover:bg-status-warning/25 dark:hover:bg-status-warning/25",
  },
  {
    value: "nah",
    icon: <CircleX className="size-3.5" />,
    label: "Nah — not for me",
    activeClass: "text-text-muted bg-text-muted/15",
    hoverClass:
      "hover:text-text-muted hover:bg-text-muted/25 dark:hover:bg-text-muted/25",
  },
  {
    value: "yah",
    icon: <CircleCheck className="size-3.5" />,
    label: "Yah — keep in rotation",
    activeClass: "text-status-success bg-status-success/15",
    hoverClass:
      "hover:text-status-success hover:bg-status-success/25 dark:hover:bg-status-success/25",
  },
  {
    value: "star",
    icon: <Star className="size-3.5" />,
    label: "Star — always welcome",
    activeClass: "text-primary bg-primary/15",
    hoverClass:
      "hover:text-primary hover:bg-primary/25 dark:hover:bg-primary/25",
  },
];

interface PreferenceToggleProps {
  value: NullablePreferenceState;
  onChange: (state: NullablePreferenceState) => void;
  disabled?: boolean;
  size?: "sm" | "default";
}

export function PreferenceToggle({
  value,
  onChange,
  disabled = false,
  size = "default",
}: PreferenceToggleProps) {
  // Side by side, a tap area wider than its button would cover the next one.
  const buttonClass = cn("after:min-w-full", size === "default" && "size-7");

  return (
    <div
      className={cn(
        "inline-flex items-center rounded-lg border border-border-muted bg-surface-sunken",
        size === "sm" ? "gap-0.5 p-0.5" : "gap-1 p-1",
      )}
    >
      {STATES.map((state) => {
        const isActive = value === state.value;
        return (
          <IconButton
            key={state.value}
            label={state.label}
            size="icon-xs"
            aria-pressed={isActive}
            disabled={disabled}
            onClick={() => onChange(isActive ? null : state.value)}
            className={cn(
              buttonClass,
              isActive
                ? [state.activeClass, state.hoverClass]
                : "text-text-faint",
            )}
          >
            {state.icon}
          </IconButton>
        );
      })}
      {value !== null && (
        <IconButton
          label="Clear preference"
          size="icon-xs"
          disabled={disabled}
          onClick={() => onChange(null)}
          className={cn(
            buttonClass,
            "text-text-faint hover:bg-destructive/20 hover:text-destructive dark:hover:bg-destructive/20",
          )}
        >
          <X />
        </IconButton>
      )}
    </div>
  );
}

/** Compact read-only preference badge for table cells */
export function PreferenceBadge({ state }: { state: PreferenceState }) {
  const config = STATES.find((s) => s.value === state);
  if (!config) return null;
  return (
    <span
      className={cn(
        "inline-flex items-center justify-center rounded-md size-5",
        config.activeClass,
      )}
      title={config.label}
    >
      {config.icon}
    </span>
  );
}
