import { AlertTriangle } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "#/lib/utils";

/** One warning or error in a conversation. The icon carries the severity. */
export function ChatNotice({
  isError = false,
  role,
  className,
  children,
}: {
  isError?: boolean;
  /** Pass `alert` where no live region around the notice announces it. */
  role?: "alert";
  className?: string;
  children: ReactNode;
}) {
  return (
    <div
      role={role}
      className={cn("flex gap-2 font-body text-sm text-text-muted", className)}
    >
      <AlertTriangle
        className={cn(
          "mt-0.5 size-3.5 shrink-0",
          isError && "text-destructive",
        )}
      />
      <p className="min-w-0 break-words">{children}</p>
    </div>
  );
}
