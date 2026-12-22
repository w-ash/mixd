import { Check, Loader2, X } from "lucide-react";

/** How one step of a reply (a tool call, or a code run) stands. */
export type StepState = "running" | "done" | "failed" | "stopped";

/** A step that has no result still runs only while its reply streams. */
export function stepState({
  hasResult,
  isError,
  isActive,
}: {
  hasResult: boolean;
  isError: boolean;
  isActive: boolean;
}): StepState {
  if (hasResult) return isError ? "failed" : "done";
  return isActive ? "running" : "stopped";
}

export function StepIcon({ state }: { state: StepState }) {
  if (state === "running") return <Loader2 className="size-3 animate-spin" />;
  if (state === "done") return <Check className="size-3" />;
  return <X className="size-3" />;
}
