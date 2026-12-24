import { ExternalLink } from "lucide-react";
import { Link } from "react-router";

import { ChatCard } from "#/components/chat/ChatCard";
import { OperationProgress } from "#/components/shared/OperationProgress";
import { useOperationProgress } from "#/hooks/useOperationProgress";
import { runPath } from "#/lib/operation-types";

import type { OperationStartedResult } from "./operation-progress-types";

/**
 * Live progress for a long-running operation the assistant launched (import,
 * playlist sync, workflow run). Subscribes to the operation's SSE stream via
 * the shared {@link useOperationProgress} hook and renders the same
 * {@link OperationProgress} bar the settings pages use, inside a compact
 * chat-card shell that matches WorkflowPreviewCard / ConfirmationCard.
 *
 * Terminal states (complete/failed/cancelled) are modelled by the hook and
 * rendered by OperationProgress — the card just keeps its shell around them.
 * When the backend recorded a persistent run, "Open run" deep-links to the
 * activity row (`/settings/activity?run=<id>`), the app's run-detail view.
 */
export function OperationProgressCard({
  result,
}: {
  result: OperationStartedResult;
}) {
  const { progress } = useOperationProgress(result.operation_id);

  return (
    <ChatCard
      title={result.description}
      aside={
        result.run_id && (
          <Link
            to={runPath({ id: result.run_id })}
            className="inline-flex shrink-0 items-center gap-1 font-display text-xs text-primary underline-offset-2 hover:underline"
          >
            <ExternalLink className="size-3" />
            Open run
          </Link>
        )
      }
    >
      {progress ? (
        <OperationProgress progress={progress} />
      ) : (
        <p className="font-body text-xs text-text-muted">Connecting…</p>
      )}
    </ChatCard>
  );
}
