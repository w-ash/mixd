import {
  AlertTriangle,
  CheckCircle2,
  Circle,
  Info,
  Loader2,
  type LucideIcon,
  XCircle,
} from "lucide-react";
import { cn } from "#/lib/utils";

type StatusVariant =
  | "success"
  | "warning"
  | "error"
  | "info"
  | "progress"
  | "neutral";

interface StatusIndicatorProps {
  variant: StatusVariant;
  label: string;
  detail?: string;
  size?: "sm" | "md";
  /** Leave the label to screen readers. The icon still tells the variants apart. */
  labelHidden?: boolean;
}

export const variantColorClass: Record<StatusVariant, string> = {
  success: "text-status-connected",
  warning: "text-status-expired",
  error: "text-destructive",
  info: "text-status-syncing",
  progress: "text-status-syncing",
  neutral: "text-text-muted",
};

const variantIcon: Record<StatusVariant, LucideIcon> = {
  success: CheckCircle2,
  warning: AlertTriangle,
  error: XCircle,
  info: Info,
  progress: Loader2,
  neutral: Circle,
};

/** Map a match confidence score (0-100) to a status variant. */
export function confidenceVariant(confidence: number): StatusVariant {
  if (confidence >= 80) return "success";
  if (confidence >= 50) return "warning";
  return "error";
}

/** Map a sync status string to a status variant. */
export function syncStatusVariant(status: string): StatusVariant {
  switch (status) {
    case "synced":
      return "success";
    case "syncing":
      return "progress";
    case "error":
      return "error";
    default:
      return "neutral";
  }
}

/**
 * Semantic status indicator combining icon + color + text label.
 * Never a bare colored dot: each variant has its own icon.
 */
export function StatusIndicator({
  variant,
  label,
  detail,
  size = "sm",
  labelHidden = false,
}: StatusIndicatorProps) {
  const Icon = variantIcon[variant];
  const iconSize = size === "sm" ? "size-3" : "size-3.5";

  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5",
        variantColorClass[variant],
      )}
    >
      <Icon
        className={cn(iconSize, variant === "progress" && "animate-spin")}
      />
      <span
        className={cn(
          "font-body",
          size === "sm" ? "text-xs" : "text-sm",
          labelHidden && "sr-only",
        )}
      >
        {label}
      </span>
      {detail && (
        <span className="text-text-faint font-body text-xs">{detail}</span>
      )}
    </span>
  );
}
