import { X } from "lucide-react";

import type { PreferenceState } from "#/api/generated/model";
import { IconButton } from "#/components/ui/icon-button";
import { PREFERENCES, type Preference } from "#/lib/preferences";
import { cn } from "#/lib/utils";

export type { PreferenceState };

type NullablePreferenceState = PreferenceState | null;

const describe = ({ name, meaning }: Preference) => `${name} — ${meaning}`;

/** `text-current` keeps a rating its color where icons have one by default. */
const ICON = "size-3.5 text-current";

interface PreferenceToggleProps {
  value: NullablePreferenceState;
  onChange: (state: NullablePreferenceState) => void;
  /** Say beside the buttons what the rating means. A touch screen has no tooltip. */
  showMeaning?: boolean;
}

export function PreferenceToggle({
  value,
  onChange,
  showMeaning = false,
}: PreferenceToggleProps) {
  // Side by side, a tap area wider than its button would cover the next one.
  const buttonClass = "size-7 after:min-w-full pointer-coarse:size-11";

  const buttons = (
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
            <state.icon className={ICON} />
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
  if (!showMeaning) return buttons;

  const chosen = PREFERENCES.find((state) => state.value === value);
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      {buttons}
      <p className="text-sm text-text-muted">
        {chosen ? (
          <>
            <span className="font-display font-medium text-text">
              {chosen.name}
            </span>{" "}
            · {chosen.meaning}
          </>
        ) : (
          "Not rated yet"
        )}
      </p>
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
      <config.icon className={ICON} />
    </span>
  );
}
