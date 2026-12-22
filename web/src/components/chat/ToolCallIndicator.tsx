import type { ToolCall } from "#/stores/chat-store";

import { StepIcon, type StepState, stepState } from "./StepIcon";

// What each lookup reads, in the user's words. A tool that is not here falls
// back to its humanized id. Write tools need no entry: their card names the
// change.
const LOOKUP_LABELS: Record<string, string> = {
  query_library: "your library",
  query_plays: "your plays",
  query_stats: "your stats",
  query_playlists: "your playlists",
  query_playlist_links: "your playlist links",
  query_operations: "recent imports",
  query_schedules: "your schedules",
  query_workflow_history: "past workflow runs",
  list_tags: "your tags",
  list_user_workflows: "your workflows",
  get_workflow: "the workflow",
  validate_workflow_def: "the workflow",
  preview_workflow: "a sample of the workflow",
  describe_node: "the workflow steps",
  get_discogs_snapshot: "your Discogs collection",
  get_tidal_snapshot: "your TIDAL library",
};

function humanize(name: string): string {
  return name.replace(/^(get|query|list)_/, "").replaceAll("_", " ");
}

/** What the assistant does with a tool: now, when done, when it fails or stops. */
function phrases({ name, kind }: ToolCall): Record<StepState, string> {
  if (kind === "write") {
    return {
      running: "Preparing a change…",
      done: "Prepared a change",
      failed: "Couldn't prepare the change",
      stopped: "Stopped before proposing a change",
    };
  }
  if (name === "generate_workflow_def") {
    return {
      running: "Drafting a workflow…",
      done: "Drafted a workflow",
      failed: "Couldn't draft the workflow",
      stopped: "Stopped drafting the workflow",
    };
  }
  if (kind === "agentic") {
    const label =
      name === "delegate_analysis" ? "deep analysis" : humanize(name);
    return {
      running: `Running ${label}…`,
      done: `Ran ${label}`,
      failed: `Couldn't finish ${label}`,
      stopped: `Stopped ${label}`,
    };
  }
  const label = LOOKUP_LABELS[name] ?? humanize(name);
  return {
    running: `Looking up ${label}…`,
    done: `Checked ${label}`,
    failed: `Couldn't check ${label}`,
    stopped: `Stopped looking up ${label}`,
  };
}

export function ToolCallIndicator({
  toolCall,
  isActive,
}: {
  toolCall: ToolCall;
  /** The reply is still streaming, so a missing result can still arrive. */
  isActive: boolean;
}) {
  const state = stepState({
    hasResult: toolCall.result !== undefined,
    isError: toolCall.isError ?? false,
    isActive,
  });

  return (
    <span className="inline-flex items-center gap-1.5 rounded-full border border-border px-2.5 py-1 font-display text-xs text-text-muted">
      <StepIcon state={state} />
      {phrases(toolCall)[state]}
    </span>
  );
}
