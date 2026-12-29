import { create } from "zustand";

import { type EffortChoice, getStoredEffort, storeEffort } from "#/lib/effort";

/**
 * Hard cap on messages retained in a single conversation. Both message-adding
 * actions refuse to grow the array past this, so the UI guard and the store
 * agree even if a caller forgets to check. Start a new conversation to reset.
 */
export const MESSAGE_CAP = 50;

/**
 * Soft threshold: once the conversation reaches this many messages the UI
 * shows a "running low on room" nudge, while sending still works up to the cap.
 */
export const SOFT_WARN_THRESHOLD = 45;

export type ToolKind = "read" | "write" | "agentic";

export interface ToolCall {
  id: string;
  name: string;
  /** Side-effect class. Coerced once at the untyped-JSON SSE boundary. */
  kind: ToolKind;
  result?: unknown;
  isError?: boolean;
}

export interface CodeExecution {
  id: string;
  command: string;
  stdout?: string;
  stderr?: string;
  returnCode?: number;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  isStreaming?: boolean;
  /** The user stopped the reply before it was complete. */
  isStopped?: boolean;
  error?: { code: string; message: string };
  toolCalls?: ToolCall[];
  codeExecutions?: CodeExecution[];
}

/**
 * Where a proposed action stands. The server runs an action at most once: the
 * first confirmation it receives removes the action, and a later one finds
 * nothing.
 */
export type ConfirmationState =
  | "pending"
  | "confirming"
  /** Confirming again, after a confirmation that got no answer. */
  | "reconfirming"
  | "cancelling"
  | "confirmed"
  | "cancelled"
  /** The server ran the action, and the action itself failed. */
  | "failed"
  /** Sent, but no answer came back, so the action may have run. */
  | "unanswered"
  /** Gone before any confirmation could reach it, so nothing ran. */
  | "expired"
  /** Gone after an unanswered confirmation, so nobody can tell if it ran. */
  | "unknown";

/** What the user does to a proposed action, and what the server answers. */
export type ConfirmationEvent =
  | "confirm"
  | "cancel"
  | "accepted"
  /** Refused before the server looked at the action. */
  | "refused"
  | "failed"
  | "gone"
  /** The request ended with no answer. */
  | "lost";

/** An event that has no entry for a state changes nothing. */
const TRANSITIONS: Record<
  ConfirmationEvent,
  Partial<Record<ConfirmationState, ConfirmationState>>
> = {
  confirm: { pending: "confirming", unanswered: "reconfirming" },
  cancel: { pending: "cancelling" },
  accepted: {
    confirming: "confirmed",
    reconfirming: "confirmed",
    cancelling: "cancelled",
  },
  refused: {
    confirming: "pending",
    reconfirming: "unanswered",
    cancelling: "pending",
  },
  failed: {
    confirming: "failed",
    reconfirming: "failed",
    cancelling: "pending",
  },
  gone: { confirming: "expired", reconfirming: "unknown" },
  // A lost cancel ran nothing. A lost confirmation may have run.
  lost: {
    confirming: "unanswered",
    reconfirming: "unanswered",
    cancelling: "pending",
  },
};

/** The user decided, and the server has not answered. */
export const isInFlight = (state: ConfirmationState): boolean =>
  ["confirming", "reconfirming", "cancelling"].includes(state);

/** The action is over, so its card asks nothing more. */
export const isSettled = (state: ConfirmationState): boolean =>
  ["confirmed", "cancelled", "failed", "expired", "unknown"].includes(state);

interface ChatState {
  // Conversation data
  messages: ChatMessage[];
  abortController: AbortController | null;
  isPanelOpen: boolean;
  confirmationStates: Record<string, ConfirmationState>;
  effort: EffortChoice;

  // Actions - message lifecycle
  addUserMessage: (text: string) => string;
  startAssistantMessage: () => string;
  appendToken: (id: string, text: string) => void;
  completeMessage: (id: string) => void;
  setMessageError: (id: string, code: string, message: string) => void;
  removeLastAssistantMessage: () => void;

  // Actions - tool + code executions
  addToolCall: (
    messageId: string,
    toolId: string,
    name: string,
    kind: ToolKind,
  ) => void;
  setToolResult: (
    messageId: string,
    toolId: string,
    name: string,
    result: unknown,
    isError: boolean,
  ) => void;
  addCodeExecution: (
    messageId: string,
    codeId: string,
    command: string,
  ) => void;
  setCodeResult: (
    messageId: string,
    codeId: string,
    stdout: string,
    stderr: string,
    returnCode: number,
  ) => void;

  // Actions - panel + streaming
  setAbortController: (c: AbortController | null) => void;
  stopStreaming: () => void;
  setPanelOpen: (open: boolean) => void;
  togglePanel: () => void;
  clearMessages: () => void;

  // Actions - confirmation, effort
  sendConfirmationEvent: (actionId: string, event: ConfirmationEvent) => void;
  setEffort: (choice: EffortChoice) => void;
}

/**
 * Whether any message in the conversation is still streaming. Derived from the
 * messages rather than a stored flag, so display and per-message state can
 * never disagree (there is no global `isStreaming` to fall out of sync).
 */
export const selectIsStreaming = (s: ChatState): boolean =>
  s.messages.some((m) => m.isStreaming);

/**
 * How many more messages the user can add before the conversation is full.
 * A question needs its own place, one for the reply, and one for the answer to
 * an approval that the reply asks for.
 */
export const selectRemaining = (s: Pick<ChatState, "messages">): number =>
  Math.max(0, MESSAGE_CAP - 2 - s.messages.length);

/** A decision needs an idle conversation, and room for the reply to it. */
export const selectCanDecide = (s: ChatState): boolean =>
  !selectIsStreaming(s) && s.messages.length < MESSAGE_CAP;

/** The empty-conversation state, fresh each call (new array/object refs).
 *  Single source for the store's initial values and `clearMessages`, so they
 *  can't drift apart. Excludes `isPanelOpen` and `effort`, which survive a
 *  "New conversation" (the panel stays open; the effort choice is a persisted
 *  preference). */
function initialConversationState(): Pick<
  ChatState,
  "messages" | "abortController" | "confirmationStates"
> {
  return {
    messages: [],
    abortController: null,
    confirmationStates: {},
  };
}

function updateMessage(
  messages: ChatMessage[],
  id: string,
  updater: (msg: ChatMessage) => ChatMessage,
): ChatMessage[] {
  return messages.map((m) => (m.id === id ? updater(m) : m));
}

export const useChatStore = create<ChatState>()((set) => ({
  // Initial state
  ...initialConversationState(),
  isPanelOpen: false,
  effort: getStoredEffort(),

  // Message lifecycle
  addUserMessage: (text) => {
    const id = crypto.randomUUID();
    let added = false;
    set((s) => {
      // Defense in depth: the panel guards the send, but the store is the last
      // word on the cap so no caller can grow the array past it.
      if (s.messages.length >= MESSAGE_CAP) return s;
      added = true;
      return {
        messages: [...s.messages, { id, role: "user" as const, content: text }],
      };
    });
    return added ? id : "";
  },

  startAssistantMessage: () => {
    const id = crypto.randomUUID();
    let added = false;
    set((s) => {
      if (s.messages.length >= MESSAGE_CAP) return s;
      added = true;
      return {
        messages: [
          ...s.messages,
          { id, role: "assistant" as const, content: "", isStreaming: true },
        ],
      };
    });
    return added ? id : "";
  },

  appendToken: (id, text) =>
    set((s) => ({
      messages: updateMessage(s.messages, id, (m) => ({
        ...m,
        content: m.content + text,
      })),
    })),

  completeMessage: (id) =>
    set((s) => ({
      messages: updateMessage(s.messages, id, (m) => ({
        ...m,
        isStreaming: false,
      })),
      abortController: null,
    })),

  setMessageError: (id, code, message) =>
    set((s) => ({
      messages: updateMessage(s.messages, id, (m) => ({
        ...m,
        isStreaming: false,
        error: { code, message },
      })),
      abortController: null,
    })),

  removeLastAssistantMessage: () =>
    set((s) => {
      const last = s.messages.at(-1);
      if (last?.role !== "assistant") return s;
      return { messages: s.messages.slice(0, -1) };
    }),

  // Tool + code executions
  addToolCall: (messageId, toolId, name, kind) =>
    set((s) => ({
      messages: updateMessage(s.messages, messageId, (m) => ({
        ...m,
        toolCalls: [...(m.toolCalls ?? []), { id: toolId, name, kind }],
      })),
    })),

  setToolResult: (messageId, toolId, name, result, isError) =>
    set((s) => ({
      messages: updateMessage(s.messages, messageId, (m) => {
        const calls = m.toolCalls ?? [];
        // UPSERT: a synthetic operation_started frame arrives as a tool_result
        // with no preceding tool_start, so append a fresh ToolCall for it (a
        // write) instead of dropping the frame — that lets the card render.
        const exists = calls.some((tc) => tc.id === toolId);
        return {
          ...m,
          toolCalls: exists
            ? calls.map((tc) =>
                tc.id === toolId ? { ...tc, result, isError } : tc,
              )
            : [...calls, { id: toolId, name, kind: "write", result, isError }],
        };
      }),
    })),

  addCodeExecution: (messageId, codeId, command) =>
    set((s) => ({
      messages: updateMessage(s.messages, messageId, (m) => ({
        ...m,
        codeExecutions: [...(m.codeExecutions ?? []), { id: codeId, command }],
      })),
    })),

  setCodeResult: (messageId, codeId, stdout, stderr, returnCode) =>
    set((s) => ({
      messages: updateMessage(s.messages, messageId, (m) => ({
        ...m,
        codeExecutions: (m.codeExecutions ?? []).map((ce) =>
          ce.id === codeId ? { ...ce, stdout, stderr, returnCode } : ce,
        ),
      })),
    })),

  // Panel + streaming
  setAbortController: (c) => set({ abortController: c }),

  // Finalize a user-aborted stream. The SSE reader returns cleanly on abort, so
  // no onDone/onError fires to do this for us.
  stopStreaming: () =>
    set((s) => ({
      messages: s.messages.map((m) =>
        m.isStreaming ? { ...m, isStreaming: false, isStopped: true } : m,
      ),
      abortController: null,
    })),

  setPanelOpen: (open) => set({ isPanelOpen: open }),

  togglePanel: () => set((s) => ({ isPanelOpen: !s.isPanelOpen })),

  clearMessages: () => set(initialConversationState()),

  // Confirmation, effort
  sendConfirmationEvent: (actionId, event) =>
    set((s) => {
      const state = s.confirmationStates[actionId] ?? "pending";
      return {
        confirmationStates: {
          ...s.confirmationStates,
          [actionId]: TRANSITIONS[event][state] ?? state,
        },
      };
    }),

  setEffort: (choice) => {
    storeEffort(choice);
    set({ effort: choice });
  },
}));

// --- Pure helpers over conversation state -----------------------------------

const isDraft = (tc: ToolCall): boolean =>
  tc.name === "generate_workflow_def" && !tc.isError;

/** What the user must know before confirming a proposed action. */
export interface ProposalNotes {
  /** What it changes, one line each. */
  changes?: string[];
  warning?: string;
}

/** Reads the notes from a proposal's `details`, which come as untyped JSON. */
export function proposalNotes(
  details: Record<string, unknown> | undefined,
): ProposalNotes {
  const { changes, warning } = details ?? {};
  return {
    changes:
      Array.isArray(changes) &&
      changes.every((line) => typeof line === "string")
        ? changes
        : undefined,
    warning: typeof warning === "string" && warning ? warning : undefined,
  };
}

/** The save that a preview card's button confirms. */
export interface SaveProposal extends ProposalNotes {
  actionId: string;
  mode: "create" | "update";
}

/** The live save_workflow proposal of a tool call, if it has one. */
export function saveProposalOf(tc: ToolCall): SaveProposal | undefined {
  if (tc.name !== "save_workflow" || tc.isError) return undefined;
  const result = tc.result as
    | {
        status?: unknown;
        action_id?: unknown;
        details?: Record<string, unknown>;
      }
    | undefined;
  if (
    result?.status !== "pending_confirmation" ||
    typeof result.action_id !== "string"
  ) {
    return undefined;
  }
  return {
    actionId: result.action_id,
    mode: result.details?.mode === "update" ? "update" : "create",
    ...proposalNotes(result.details),
  };
}

/**
 * The newest live save_workflow proposal for the newest workflow draft: the last
 * non-error `save_workflow` result that waits for confirmation, looking back no
 * further than the draft itself. A proposal from before the draft saves another
 * one. A preview card whose own turn carried no proposal uses this to find the
 * action that its Save button confirms.
 */
export function findLatestSaveProposal(
  messages: ChatMessage[],
): SaveProposal | null {
  for (let i = messages.length - 1; i >= 0; i--) {
    const calls = messages[i].toolCalls ?? [];
    for (let j = calls.length - 1; j >= 0; j--) {
      const tc = calls[j];
      if (isDraft(tc)) return null;
      const proposal = saveProposalOf(tc);
      if (proposal) return proposal;
    }
  }
  return null;
}

/**
 * The id of the newest generate_workflow_def tool call in the conversation —
 * older preview cards compare against it and collapse as superseded.
 */
export function findLatestGenerateToolCallId(
  messages: ChatMessage[],
): string | null {
  for (let i = messages.length - 1; i >= 0; i--) {
    const calls = messages[i].toolCalls ?? [];
    for (let j = calls.length - 1; j >= 0; j--) {
      if (isDraft(calls[j])) {
        return calls[j].id;
      }
    }
  }
  return null;
}

/**
 * The user message that triggered the assistant message containing the given
 * id — the `prompt` recorded with feedback on a generated workflow.
 */
export function findTriggeringPrompt(
  messages: ChatMessage[],
  messageId: string,
): string | null {
  const index = messages.findIndex((m) => m.id === messageId);
  for (let i = (index === -1 ? messages.length : index) - 1; i >= 0; i--) {
    if (messages[i].role === "user") return messages[i].content;
  }
  return null;
}
