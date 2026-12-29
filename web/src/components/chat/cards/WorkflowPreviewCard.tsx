import { ExternalLink, ThumbsDown, ThumbsUp, Workflow } from "lucide-react";
import { lazy, Suspense, useState } from "react";
import { Link } from "react-router";
import { useShallow } from "zustand/react/shallow";

import { usePostChatFeedbackApiV1ChatFeedbackPost } from "#/api/generated/chat/chat";
import type { ChatFeedbackRequest } from "#/api/generated/model";
import { ChatCard } from "#/components/chat/ChatCard";
import {
  ConfirmationControls,
  type ConfirmationWords,
} from "#/components/chat/ConfirmationControls";
import {
  ProposalChanges,
  ProposalWarning,
} from "#/components/chat/ProposalNotes";
import { PipelineStrip } from "#/components/shared/PipelineStrip";
import { Button } from "#/components/ui/button";
import {
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "#/components/ui/dialog";
import { IconButton } from "#/components/ui/icon-button";
import { ResponsiveDialog } from "#/components/ui/responsive-dialog";
import { pluralize } from "#/lib/pluralize";
import { cn } from "#/lib/utils";
import {
  findLatestGenerateToolCallId,
  findLatestSaveProposal,
  findTriggeringPrompt,
  isSettled,
  type SaveProposal,
  useChatStore,
} from "#/stores/chat-store";

import type { GenerateWorkflowResult } from "./workflow-preview-types";

// Lazy: React Flow and ELK must stay out of the chat panel's bundle, which any
// page can load.
const WorkflowGraph = lazy(() =>
  import("#/components/shared/WorkflowGraph").then((m) => ({
    default: m.WorkflowGraph,
  })),
);

// --- Feedback row -------------------------------------------------------------

/**
 * Thumbs on a generated draft. Explicit thumbs are the only recorded
 * feedback — a save is its own durable acceptance signal. Thumbs-down opens
 * a note field first (the most actionable feedback per the v0.9.0 spec);
 * thumbs-up posts immediately.
 */
function FeedbackRow({
  workflowDef,
  messageId,
}: {
  workflowDef: GenerateWorkflowResult["workflow_def"];
  messageId?: string;
}) {
  const [noteOpen, setNoteOpen] = useState(false);
  const [note, setNote] = useState("");
  const feedback = usePostChatFeedbackApiV1ChatFeedbackPost();

  // UI is driven entirely by the mutation state (no optimistic local flag): a
  // failed POST re-enables the thumbs so the user can retry, rather than being
  // silently stuck on a "thanks" that never reached the server.
  const submit = (signal: "positive" | "negative", noteText?: string) => {
    const prompt =
      (messageId &&
        findTriggeringPrompt(useChatStore.getState().messages, messageId)) ||
      "";
    feedback.mutate(
      {
        data: {
          prompt,
          // Structurally JSON either way; the generated JsonValueInput union
          // doesn't unify with the typed task shape.
          generated_workflow_def:
            workflowDef as unknown as ChatFeedbackRequest["generated_workflow_def"],
          signal,
          note: noteText || null,
        },
      },
      { onSuccess: () => setNoteOpen(false) },
    );
  };

  if (feedback.isSuccess) {
    return (
      <p className="mt-2 font-body text-xs text-text-muted">
        Thanks for the feedback.
      </p>
    );
  }

  return (
    <div className="mt-2 border-t border-border-muted pt-2">
      <div className="flex items-center justify-between gap-2">
        <span className="font-body text-xs text-text-muted">
          Was this draft helpful?
        </span>
        <div className="flex items-center gap-3 text-text-muted">
          <IconButton
            label="Good draft"
            disabled={feedback.isPending}
            onClick={() => submit("positive")}
          >
            <ThumbsUp className="size-3.5" />
          </IconButton>
          <IconButton
            label="Poor draft"
            aria-expanded={noteOpen}
            disabled={feedback.isPending}
            onClick={() => setNoteOpen((open) => !open)}
            className={cn(noteOpen && "text-primary")}
          >
            <ThumbsDown className="size-3.5" />
          </IconButton>
        </div>
      </div>
      {feedback.isError && (
        <p role="alert" className="mt-2 font-body text-xs text-destructive">
          Couldn't send feedback. Please try again.
        </p>
      )}
      {noteOpen && (
        <div className="mt-2 flex flex-col gap-2">
          <textarea
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="What was off about it? (optional)"
            aria-label="Feedback note"
            rows={2}
            maxLength={2000}
            className="w-full rounded-md border border-border bg-surface-sunken px-2 py-1.5 font-body text-xs text-text placeholder:text-text-muted"
          />
          <Button
            size="sm"
            variant="secondary"
            className="self-end"
            disabled={feedback.isPending}
            onClick={() => submit("negative", note.trim())}
          >
            Send feedback
          </Button>
        </div>
      )}
    </div>
  );
}

const CREATE_WORDS: ConfirmationWords = {
  confirm: "Save workflow",
  confirming: "Saving…",
  confirmed: "Saved",
  cancel: "Discard",
  cancelling: "Discarding…",
  cancelled: "Discarded",
};

const UPDATE_WORDS: ConfirmationWords = {
  ...CREATE_WORDS,
  confirm: "Save changes",
};

// --- Card ---------------------------------------------------------------------

/**
 * Renders a generate_workflow_def result as its steps, with the full graph one
 * click away and the save affordance attached. Save confirms the sibling
 * save_workflow proposal (the model proposes it in the same turn per the
 * primer's mutation rules); when the model proposed none, Save degrades to a
 * synthetic chat message, which proposes it. Superseded drafts (an older
 * generate call once a newer one exists) collapse to a one-line note so
 * refinement never leaves stale cards to scroll past.
 */
export function WorkflowPreviewCard({
  toolCallId,
  messageId,
  result,
  saveProposal,
  onConfirm,
  onCancel,
  onSendMessage,
}: {
  toolCallId: string;
  messageId?: string;
  result: GenerateWorkflowResult;
  saveProposal?: SaveProposal;
  onConfirm?: (actionId: string) => void;
  onCancel?: (actionId: string) => void;
  onSendMessage?: (text: string) => void;
}) {
  const latestGenerateId = useChatStore((s) =>
    findLatestGenerateToolCallId(s.messages),
  );
  // Fallback for cross-turn proposals: when the save_workflow proposal landed
  // in a different message than this generate call, scan the whole conversation
  // for the newest live proposal. useShallow because the helper returns a fresh
  // object each render.
  const fallbackProposal = useChatStore(
    useShallow((s) => findLatestSaveProposal(s.messages)),
  );

  const proposal = saveProposal ?? fallbackProposal ?? undefined;
  const state = useChatStore(
    (s) => (proposal && s.confirmationStates[proposal.actionId]) ?? "pending",
  );

  const superseded =
    latestGenerateId !== null && latestGenerateId !== toolCallId;
  if (superseded) {
    return (
      <p className="rounded-lg border border-border-muted px-4 py-2 font-body text-xs italic text-text-muted">
        Replaced by a newer draft below.
      </p>
    );
  }

  const def = result.workflow_def;
  const handleSave = () => {
    if (proposal && onConfirm) {
      onConfirm(proposal.actionId);
    } else {
      onSendMessage?.("Save this workflow.");
    }
  };
  const handleDiscard = () => {
    if (proposal && onCancel) {
      onCancel(proposal.actionId);
    } else {
      onSendMessage?.("Discard this draft — don't save it.");
    }
  };

  return (
    <ChatCard
      isSettled={isSettled(state)}
      title={def.name}
      aside={
        <span className="shrink-0 font-mono text-xs text-text-muted">
          {pluralize(result.task_count, "node")}
        </span>
      }
    >
      {def.description && (
        <p className="mb-3 font-body text-sm text-text-muted">
          {def.description}
        </p>
      )}

      <PipelineStrip tasks={def.tasks} />
      <ResponsiveDialog
        className="sm:max-w-5xl"
        trigger={
          <Button
            size="sm"
            variant="ghost"
            className="mobile-tap-area mt-1 -ml-2.5 text-xs text-text-muted"
          >
            <Workflow className="size-3.5" />
            View graph
          </Button>
        }
      >
        <DialogHeader>
          <DialogTitle>{def.name}</DialogTitle>
          <DialogDescription>
            The steps of this draft and how they connect.
          </DialogDescription>
        </DialogHeader>
        <div className="h-[60svh] overflow-hidden rounded-md border border-border-muted bg-surface-sunken">
          <Suspense
            fallback={
              <p className="p-4 text-sm text-text-muted">Loading graph…</p>
            }
          >
            <WorkflowGraph tasks={def.tasks} canExpand={false} />
          </Suspense>
        </div>
      </ResponsiveDialog>

      {result.warnings.length > 0 && (
        <ul className="mt-2 space-y-0.5">
          {result.warnings.map((w) => (
            <li
              key={`${w.task_id}-${w.field}-${w.message}`}
              className="font-body text-xs text-status-warning"
            >
              {w.task_id ? `${w.task_id}: ` : ""}
              {w.message}
            </li>
          ))}
        </ul>
      )}

      {proposal?.changes && (
        <div className="mt-3">
          <ProposalChanges changes={proposal.changes} />
        </div>
      )}
      {proposal?.warning && !isSettled(state) && (
        <ProposalWarning warning={proposal.warning} />
      )}

      <div className="flex items-end justify-between gap-2">
        <ConfirmationControls
          state={state}
          toolName="save_workflow"
          words={proposal?.mode === "update" ? UPDATE_WORDS : CREATE_WORDS}
          onConfirm={handleSave}
          onCancel={handleDiscard}
        />
        {state === "confirmed" && (
          <Link
            to="/workflows"
            className="inline-flex h-8 items-center gap-1 font-display text-xs text-primary underline-offset-2 hover:underline"
          >
            <ExternalLink className="size-3" />
            Open in workflows
          </Link>
        )}
      </div>

      <FeedbackRow workflowDef={def} messageId={messageId} />
    </ChatCard>
  );
}
