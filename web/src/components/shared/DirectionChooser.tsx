import { useId } from "react";

import {
  describeDirection,
  formatDirectionLabel,
  type SyncDirection,
} from "#/lib/sync-direction";
import { cn } from "#/lib/utils";

interface DirectionChooserProps {
  value: SyncDirection;
  onChange: (direction: SyncDirection) => void;
  connectorLabel: string;
  /** False for a service that takes new songs and nothing else. */
  canPush: boolean;
  /** Accessible group label (default "Sync direction"). */
  legend?: string;
}

const PULL_ONLY: readonly SyncDirection[] = ["pull"];
// pull-first: the additive, non-destructive-of-Mixd default leads.
const BOTH: readonly SyncDirection[] = [...PULL_ONLY, "push"];

/**
 * Interactive push/pull picker — the one direction control across the import,
 * link, and sync flows. Each option leads with its `direction_label` (what gets
 * overwritten) plus a plain-language line on which side wins.
 */
export function DirectionChooser({
  value,
  onChange,
  connectorLabel,
  canPush,
  legend = "Sync direction",
}: DirectionChooserProps) {
  // Unique radio-group name so multiple choosers on one page don't collide.
  const groupName = useId();

  return (
    <fieldset className="space-y-2">
      <legend className="font-display text-sm font-medium text-text">
        {legend}
      </legend>
      {(canPush ? BOTH : PULL_ONLY).map((dir) => {
        const selected = value === dir;
        return (
          <label
            key={dir}
            className={cn(
              "flex cursor-pointer items-start gap-3 rounded-md border p-3 transition-colors hover:bg-accent/30",
              selected ? "border-primary bg-primary/5" : "border-border",
            )}
          >
            <input
              type="radio"
              name={groupName}
              value={dir}
              checked={selected}
              onChange={() => onChange(dir)}
              className="mt-1"
            />
            <span>
              <span className="block font-medium text-text">
                {formatDirectionLabel(dir, connectorLabel)}
              </span>
              <span className="mt-0.5 block text-xs text-text-muted">
                {describeDirection(dir, connectorLabel)}
              </span>
            </span>
          </label>
        );
      })}
      {!canPush && (
        <p className="text-xs text-text-muted">
          {connectorLabel} can take new songs, but mixd can't keep a playlist
          there equal to this one.
        </p>
      )}
    </fieldset>
  );
}
