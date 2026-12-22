import { ChevronRight, SquareTerminal } from "lucide-react";
import { useState } from "react";
import { cn } from "#/lib/utils";
import type { CodeExecution } from "#/stores/chat-store";

import { StepIcon, stepState } from "./StepIcon";

// Renders one sandbox execution: the assistant streams `code_start`/`code_result`
// frames (v0.9.2) which the store collects into `message.codeExecutions`.

const monoBlockClass =
  "overflow-y-auto whitespace-pre-wrap break-words rounded-lg bg-surface-sunken p-3 font-mono text-xs leading-normal text-text";

export function CodeExecutionCard({
  execution,
  isActive,
}: {
  execution: CodeExecution;
  /** The reply is still streaming, so a missing result can still arrive. */
  isActive: boolean;
}) {
  const [expanded, setExpanded] = useState(false);
  const { returnCode } = execution;
  const hasOutput = Boolean(execution.stdout || execution.stderr);
  const state = stepState({
    hasResult: returnCode !== undefined,
    isError: returnCode !== 0,
    isActive,
  });
  const text = {
    running: "Running code…",
    done: "Ran code",
    failed: `Code failed (exit ${returnCode})`,
    stopped: "Stopped running code",
  }[state];

  return (
    <div className="w-full rounded-lg border border-border bg-surface px-4 py-3">
      <div
        className={cn(
          "flex items-center gap-1.5 font-display text-xs text-text-muted",
          state === "failed" && "text-destructive",
        )}
      >
        <SquareTerminal className="size-3.5" />
        <StepIcon state={state} />
        {text}
      </div>
      <pre className={cn(monoBlockClass, "mt-2 max-h-48")}>
        {execution.command}
      </pre>
      {hasOutput && (
        <button
          type="button"
          onClick={() => setExpanded((e) => !e)}
          aria-expanded={expanded}
          className="mobile-tap-area mt-2 flex items-center gap-1 rounded-md font-display text-xs text-text-muted transition-colors hover:text-text"
        >
          <ChevronRight
            className={cn(
              "size-3.5 transition-transform duration-150",
              expanded && "rotate-90",
            )}
          />
          {expanded ? "Hide output" : "Show output"}
        </button>
      )}
      {expanded && hasOutput && (
        <div className="mt-2 flex flex-col gap-2">
          {execution.stdout && (
            <pre className={monoBlockClass}>{execution.stdout}</pre>
          )}
          {execution.stderr && (
            <pre className={cn(monoBlockClass, "text-destructive")}>
              {execution.stderr}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}
