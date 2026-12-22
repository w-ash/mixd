import { CircleCheck, CircleHelp, CircleX, Star, X } from "lucide-react";
import type { ReactNode } from "react";

import type { PreferenceState } from "#/api/generated/model";
import { IconButton } from "#/components/ui/icon-button";
import { cn } from "#/lib/utils";

export type { PreferenceState };

type NullablePreferenceState = PreferenceState | null;

interface Preference {
  value: PreferenceState;
  icon: ReactNode;
  name: string;
  meaning: string;
  activeClass: string;
  /** Keeps the active color under the pointer. */
  hoverClass: string;
}

/** `text-current` keeps a preference its color where icons have one by default. */
const ICON = "size-3.5 text-current";

/** The four preferences, from "not decided" to "best". */
export const PREFERENCES: readonly Preference[] = [
  {
    value: "hmm",
    icon: <CircleHelp className={ICON} />,
    name: "Hmm",
    meaning: "need to listen",
    activeClass: "text-status-warning bg-status-warning/15",
    hoverClass:
      "hover:text-status-warning hover:bg-status-warning/25 dark:hover:bg-status-warning/25",
  },
  {
    value: "nah",
    icon: <CircleX className={ICON} />,
    name: "Nah",
    meaning: "not for me",
    activeClass: "text-text-muted bg-text-muted/15",
    hoverClass:
      "hover:text-text-muted hover:bg-text-muted/25 dark:hover:bg-text-muted/25",
  },
  {
    value: "yah",
    icon: <CircleCheck className={ICON} />,
    name: "Yah",
    meaning: "keep in rotation",
    activeClass: "text-status-success bg-status-success/15",
    hoverClass:
      "hover:text-status-success hover:bg-status-success/25 dark:hover:bg-status-success/25",
  },
  {
    value: "star",
    icon: <Star className={ICON} />,
    name: "Star",
    meaning: "always welcome",
    activeClass: "text-primary bg-primary/15",
    hoverClass:
      "hover:text-primary hover:bg-primary/25 dark:hover:bg-primary/25",
  },
];

const describe = ({ name, meaning }: Preference) => `${name} — ${meaning}`;

export function preferenceName(state: PreferenceState): string {
  return PREFERENCES.find((p) => p.value === state)?.name ?? state;
}

interface PreferenceToggleProps {
  value: NullablePreferenceState;
  onChange: (state: NullablePreferenceState) => void;
}

export function PreferenceToggle({ value, onChange }: PreferenceToggleProps) {
  // Side by side, a tap area wider than its button would cover the next one.
  const buttonClass = "size-7 after:min-w-full";

  return (
    <div className="inline-flex items-center gap-1 rounded-lg border border-border-muted bg-surface-sunken p-1">
      {PREFERENCES.map((state) => {
        const isActive = value === state.value;
        return (
          <IconButton
            key={state.value}
            label={describe(state)}
            size="icon-xs"
            aria-pressed={isActive}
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

interface PreferenceBadgeProps {
  state: PreferenceState;
  /** Set inside a control that already names the preference. */
  decorative?: boolean;
}

/** Compact read-only preference badge */
export function PreferenceBadge({ state, decorative }: PreferenceBadgeProps) {
  const config = PREFERENCES.find((s) => s.value === state);
  if (!config) return null;
  return (
    <span
      className={cn(
        "inline-flex items-center justify-center rounded-md size-5",
        config.activeClass,
      )}
      title={decorative ? undefined : describe(config)}
    >
      {config.icon}
    </span>
  );
}
