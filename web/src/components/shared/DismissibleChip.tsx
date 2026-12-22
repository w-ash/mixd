import { X } from "lucide-react";

import { Badge } from "#/components/ui/badge";
import { IconButton } from "#/components/ui/icon-button";
import { cn } from "#/lib/utils";

export type DismissibleChipFontVariant = "mono" | "display";

interface DismissibleChipProps {
  label: string;
  /** `"mono"` for user-authored tokens (tags, IDs); `"display"` (default) for
   * system-authored labels (filter facets, active-filter summaries). */
  fontVariant?: DismissibleChipFontVariant;
  /** When provided, a close button is rendered. Omit for read-only badges. */
  onRemove?: () => void;
  /** Accessible label override for the remove button. Defaults to `Remove ${label}`. */
  ariaRemoveLabel?: string;
  className?: string;
}

/**
 * Outline badge + optional dismiss button. Unifies the tag-chip and
 * filter-chip patterns: both render the same DOM, differing only in font
 * (mono for user-authored tokens, display for system-labeled facets).
 */
export function DismissibleChip({
  label,
  fontVariant = "display",
  onRemove,
  ariaRemoveLabel,
  className,
}: DismissibleChipProps) {
  return (
    <Badge
      variant="outline"
      className={cn(
        "max-w-full gap-1.5",
        onRemove && "overflow-visible",
        fontVariant === "mono" && "font-mono",
        className,
      )}
    >
      <span className="min-w-0 overflow-x-clip text-ellipsis">{label}</span>
      {onRemove && (
        <IconButton
          label={ariaRemoveLabel ?? `Remove ${label}`}
          size="icon-xs"
          onClick={onRemove}
          // As tall as a row of wrapped chips, so the rows do not overlap.
          className="-mr-1 size-3 after:min-h-[30px] rounded-sm text-text-muted hover:bg-transparent dark:hover:bg-transparent"
        >
          <X strokeWidth={2.5} />
        </IconButton>
      )}
    </Badge>
  );
}
