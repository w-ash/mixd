import { useQueryClient } from "@tanstack/react-query";
import { MessageSquarePlus, X } from "lucide-react";
import { useCallback } from "react";
import { matchPath, useLocation } from "react-router";

import { invalidateAllTags } from "#/api/cache-tags";
import {
  type ChatSSECallbacks,
  type ConfirmationPayload,
  sendChatMessage,
} from "#/api/chat-sse";
import { AlertBanner } from "#/components/shared/AlertBanner";
import { Button } from "#/components/ui/button";
import { IconButton } from "#/components/ui/icon-button";
import { SegmentedControl } from "#/components/ui/segmented-control";
import { useKeyboardShortcut } from "#/hooks/useKeyboardShortcut";
import { EFFORT_API_VALUES, EFFORT_OPTIONS } from "#/lib/effort";
import { pluralize } from "#/lib/pluralize";
import {
  type ConfirmationEvent,
  SOFT_WARN_THRESHOLD,
  selectCanDecide,
  selectIsStreaming,
  selectRemaining,
  useChatStore,
} from "#/stores/chat-store";

import { ChatInput } from "./ChatInput";
import { ChatMessageList } from "./ChatMessageList";
import { SuggestedQuestions } from "./SuggestedQuestions";

const closePanel = () => useChatStore.getState().setPanelOpen(false);

/** What an error code says about the decision that the request carried. */
const EVENT_BY_ERROR: Record<string, ConfirmationEvent> = {
  CHAT_UNAVAILABLE: "refused",
  RATE_LIMIT_EXCEEDED: "refused",
  UNAUTHORIZED: "refused",
  REQUEST_REJECTED: "refused",
  TOOL_EXECUTION_ERROR: "failed",
  ACTION_EXPIRED: "gone",
};

/**
 * Wire the SSE callbacks to the store for one assistant message. `onRun` runs when
 * the confirmed action has run, or may have.
 */
function buildCallbacks(
  assistantId: string,
  confirmation?: ConfirmationPayload,
  onRun?: () => void,
): ChatSSECallbacks {
  const store = useChatStore.getState();
  const settle = (event: ConfirmationEvent) => {
    if (!confirmation) return;
    store.sendConfirmationEvent(confirmation.action_id, event);
    if (confirmation.approved && event !== "refused") onRun?.();
  };
  return {
    onOpen: () => settle("accepted"),
    onToken: (text) => store.appendToken(assistantId, text),
    onToolStart: (name, id, kind) =>
      store.addToolCall(assistantId, id, name, kind),
    onToolResult: (name, id, summary, isError) =>
      store.setToolResult(assistantId, id, name, summary, isError),
    onCodeStart: (id, command) =>
      store.addCodeExecution(assistantId, id, command),
    onCodeResult: (id, stdout, stderr, returnCode) =>
      store.setCodeResult(assistantId, id, stdout, stderr, returnCode),
    onDone: () => store.completeMessage(assistantId),
    onError: (code, message) => {
      settle(EVENT_BY_ERROR[code] ?? "lost");
      store.setMessageError(assistantId, code, message);
      // The card explains an action that is gone, so no reply repeats it.
      if (code === "ACTION_EXPIRED") store.removeLastAssistantMessage();
    },
  };
}

/** Matches the workflow editor route to derive the workflow-in-context id. */
function matchWorkflowEditId(pathname: string): string | undefined {
  return matchPath("/workflows/:id/edit", pathname)?.params.id;
}

// The coarse UI section the user is on, keyed by first path segment (index →
// dashboard). Only sections the server routes tools for are emitted; anything
// else sends no page and degrades to the static core + tool-search. Keep these
// keys in sync with `_PAGE_TOOL_HINTS` in src/application/tools/registry.py.
const SECTION_BY_SEGMENT: Record<string, string> = {
  "": "dashboard",
  playlists: "playlists",
  library: "library",
  workflows: "workflows",
  imports: "imports",
};

function pageSection(pathname: string): string | undefined {
  const segment = pathname.split("/").filter(Boolean)[0] ?? "";
  // The router ignores case too.
  return SECTION_BY_SEGMENT[segment.toLowerCase()];
}

/** Open an SSE stream for the freshly-created assistant message. */
function startStream(
  assistantId: string,
  currentWorkflowId?: string,
  confirmation?: ConfirmationPayload,
  page?: string,
  onRun?: () => void,
) {
  if (!assistantId) return;
  const store = useChatStore.getState();
  // Leave out errored turns, which would confuse the model, and turns with no
  // text, which the API rejects: the placeholder for this reply, and replies
  // that were stopped early. The API joins user turns that end up adjacent.
  const apiMessages = store.messages
    .filter((m) => !m.error && m.content.trim() !== "")
    .map((m) => ({ role: m.role, content: m.content }));
  const controller = new AbortController();
  store.setAbortController(controller);
  if (confirmation) {
    const { action_id, approved } = confirmation;
    store.sendConfirmationEvent(action_id, approved ? "confirm" : "cancel");
    controller.signal.addEventListener("abort", () =>
      store.sendConfirmationEvent(action_id, "lost"),
    );
  }
  void sendChatMessage(
    apiMessages,
    buildCallbacks(assistantId, confirmation, onRun),
    controller.signal,
    confirmation,
    EFFORT_API_VALUES[store.effort],
    currentWorkflowId,
    page,
  );
}

export function ChatPanel({ fullScreen = false }: { fullScreen?: boolean }) {
  const queryClient = useQueryClient();
  const messages = useChatStore((s) => s.messages);
  const isStreaming = useChatStore(selectIsStreaming);
  const effort = useChatStore((s) => s.effort);
  const setEffort = useChatStore((s) => s.setEffort);
  const { pathname } = useLocation();
  const currentWorkflowId = matchWorkflowEditId(pathname);
  const page = pageSection(pathname);

  const sendQuestion = useCallback(
    (text: string) => {
      const store = useChatStore.getState();
      if (selectIsStreaming(store) || selectRemaining(store) === 0) return;

      store.addUserMessage(text);
      startStream(
        store.startAssistantMessage(),
        currentWorkflowId,
        undefined,
        page,
      );
    },
    [currentWorkflowId, page],
  );

  const handleRegenerate = useCallback(() => {
    const store = useChatStore.getState();
    if (selectIsStreaming(store)) return;
    const last = store.messages.at(-1);
    if (last?.role !== "assistant") return;

    store.removeLastAssistantMessage();
    startStream(
      store.startAssistantMessage(),
      currentWorkflowId,
      undefined,
      page,
    );
  }, [currentWorkflowId, page]);

  const handleNewConversation = useCallback(() => {
    const store = useChatStore.getState();
    store.abortController?.abort();
    store.clearMessages();
  }, []);

  // One resolution path for both Save/Confirm and Discard/Cancel.
  const resolveConfirmation = useCallback(
    (actionId: string, approved: boolean) => {
      const store = useChatStore.getState();
      if (!selectCanDecide(store)) return;
      startStream(
        store.startAssistantMessage(),
        currentWorkflowId,
        { action_id: actionId, approved },
        page,
        () => void invalidateAllTags(queryClient),
      );
    },
    [currentWorkflowId, page, queryClient],
  );

  const handleConfirm = useCallback(
    (actionId: string) => resolveConfirmation(actionId, true),
    [resolveConfirmation],
  );

  const handleCancel = useCallback(
    (actionId: string) => resolveConfirmation(actionId, false),
    [resolveConfirmation],
  );

  const handleStop = useCallback(() => {
    const store = useChatStore.getState();
    store.abortController?.abort();
    store.stopStreaming();
  }, []);

  // Escape closes the panel (not on the full-screen mobile route).
  useKeyboardShortcut(["Escape"], closePanel, {
    enabled: !fullScreen,
    inFields: true,
  });

  const hasMessages = messages.length > 0;
  // Only a reply that follows a question has something to ask again. The reply
  // to a confirmation follows the assistant's own proposal.
  const canRegenerate =
    !isStreaming &&
    messages.at(-1)?.role === "assistant" &&
    messages.at(-2)?.role === "user";
  const remaining = selectRemaining({ messages });
  const isFull = remaining === 0;
  const nearLimit = !isFull && messages.length >= SOFT_WARN_THRESHOLD;

  return (
    <div className="flex h-full min-w-0 flex-1 flex-col">
      {!fullScreen && (
        <div className="flex h-14 shrink-0 items-center justify-between border-b border-border pr-3 pl-4">
          <h2 className="font-display text-sm font-medium text-text">
            Assistant
          </h2>
          <IconButton
            label="Close chat"
            className="text-text-muted"
            onClick={closePanel}
          >
            <X />
          </IconButton>
        </div>
      )}

      {hasMessages ? (
        <ChatMessageList
          messages={messages}
          onConfirm={handleConfirm}
          onCancel={handleCancel}
          onSendMessage={sendQuestion}
          onRegenerate={canRegenerate ? handleRegenerate : undefined}
        />
      ) : (
        <SuggestedQuestions onSelect={sendQuestion} />
      )}

      <div className="border-t border-border">
        <div className="mx-auto flex max-w-3xl flex-col gap-2 px-4 py-3">
          {isFull && (
            <>
              <AlertBanner title="This conversation is full. Start a new one to continue." />
              <div className="action-row">
                <Button
                  size="sm"
                  className="grow"
                  onClick={handleNewConversation}
                >
                  <MessageSquarePlus />
                  New conversation
                </Button>
              </div>
            </>
          )}
          {nearLimit && (
            <AlertBanner
              title={`This conversation is getting long — ${pluralize(remaining, "message")} left before you'll need a new one.`}
            />
          )}
          <ChatInput
            onSubmit={sendQuestion}
            isStreaming={isStreaming}
            isFull={isFull}
            onStop={handleStop}
          />
          <div className="flex h-8 items-center gap-2">
            <span
              aria-hidden="true"
              className="font-display text-xs text-text-muted"
            >
              Effort
            </span>
            <SegmentedControl
              label="Reasoning effort"
              size="sm"
              options={EFFORT_OPTIONS}
              value={effort}
              onValueChange={setEffort}
            />
            {hasMessages && !isFull && (
              <IconButton
                label="New conversation"
                className="ml-auto text-text-muted"
                onClick={handleNewConversation}
              >
                <MessageSquarePlus />
              </IconButton>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
