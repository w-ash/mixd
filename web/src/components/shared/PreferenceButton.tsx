import { CircleDashed } from "lucide-react";
import type { ComponentProps } from "react";

import { IconButton } from "#/components/ui/icon-button";
import { preferenceName } from "#/lib/preferences";

import { PreferenceMenu } from "./PreferenceMenu";
import { PreferenceBadge, type PreferenceState } from "./PreferenceToggle";

interface PreferenceButtonProps
  extends Pick<
    ComponentProps<typeof IconButton>,
    "size" | "tooltipSide" | "className"
  > {
  /** The track's title, for the button's name. */
  title: string;
  value: PreferenceState | null;
  onChange: (state: PreferenceState | null) => void;
  onOpenChange?: (isOpen: boolean) => void;
}

/** One track's preference badge, or a mark when there is none, as a menu button. */
export function PreferenceButton({
  title,
  value,
  onChange,
  onOpenChange,
  ...button
}: PreferenceButtonProps) {
  return (
    <PreferenceMenu
      value={value}
      onChange={onChange}
      onOpenChange={onOpenChange}
    >
      <IconButton
        label={`Preference for ${title}: ${value ? preferenceName(value) : "not set"}`}
        {...button}
      >
        {value ? (
          <PreferenceBadge state={value} decorative />
        ) : (
          <CircleDashed />
        )}
      </IconButton>
    </PreferenceMenu>
  );
}
