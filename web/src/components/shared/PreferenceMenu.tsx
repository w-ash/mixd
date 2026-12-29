import type { ReactNode } from "react";

import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "#/components/ui/dropdown-menu";
import { PREFERENCES } from "#/lib/preferences";

import { PreferenceBadge, type PreferenceState } from "./PreferenceToggle";

interface PreferenceMenuProps {
  /** The current preference. `undefined` when the tracks have different ones. */
  value: PreferenceState | null | undefined;
  onChange: (state: PreferenceState | null) => void;
  onOpenChange?: (isOpen: boolean) => void;
  /** The edge of the button that the menu lines up with. */
  align?: "start" | "end";
  /** The button that opens the menu. */
  children: ReactNode;
}

/** Every rating and Clear, for places too small for `PreferenceToggle`. */
export function PreferenceMenu({
  value,
  onChange,
  onOpenChange,
  align = "end",
  children,
}: PreferenceMenuProps) {
  return (
    <DropdownMenu onOpenChange={onOpenChange}>
      <DropdownMenuTrigger asChild>{children}</DropdownMenuTrigger>
      <DropdownMenuContent align={align}>
        <DropdownMenuRadioGroup
          value={value ?? ""}
          onValueChange={(state) => onChange(state as PreferenceState)}
        >
          {PREFERENCES.map(({ value: state, name, meaning }) => (
            <DropdownMenuRadioItem key={state} value={state}>
              <PreferenceBadge state={state} decorative />
              <span className="flex items-baseline gap-2">
                <span className="w-9">{name}</span>
                <span className="font-body text-text-muted">{meaning}</span>
              </span>
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          disabled={value === null}
          onSelect={() => onChange(null)}
        >
          Clear preference
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
