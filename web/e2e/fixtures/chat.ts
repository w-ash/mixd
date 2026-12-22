/** A two-turn conversation: a lookup, then a write that asks for approval. */
import { type ApiMocks, type SSEFrame, sse } from "./route-mock";
import { LIBRARY } from "./tracks";

export const CHAT_QUESTIONS = [
  "Which starred tracks have I played most?",
  "Make a playlist from those called Star Rotation",
] as const;

const frames = (...events: object[]): SSEFrame[] =>
  [...events, { type: "done" }].map((data) => ({ data }));

const starred = LIBRARY.filter((track) => track.preference === "star");

const LOOKUP = frames(
  {
    type: "tool_start",
    id: "tool-1",
    name: "get_starred_tracks",
    kind: "read",
  },
  {
    type: "tool_result",
    id: "tool-1",
    name: "get_starred_tracks",
    summary: {
      total: starred.length,
      tracks: starred.map((track) => ({
        title: track.title,
        artist: track.artists[0].name,
        plays: track.total_plays,
      })),
    },
    is_error: false,
  },
  { type: "token", text: "**Glass Harbour** leads with 143 plays. " },
  {
    type: "token",
    text: "Two more from *Mira Solene* follow it:\n\n- Mothlight\n- The Long Exhale",
  },
);

const PROPOSAL = frames(
  { type: "token", text: "Here is the playlist, ready for you to approve." },
  { type: "tool_start", id: "tool-2", name: "create_playlist", kind: "write" },
  {
    type: "tool_result",
    id: "tool-2",
    name: "create_playlist",
    summary: {
      status: "pending_confirmation",
      action_id: "action-1",
      description: "Create the playlist “Star Rotation”",
      details: { changes: starred.map((track) => `Add ${track.title}`) },
    },
    is_error: false,
  },
);

export const chatMocks: ApiMocks = {
  "POST /chat": ({ body }) => {
    const { messages } = body as { messages: unknown[] };
    return sse(messages.length === 1 ? LOOKUP : PROPOSAL);
  },
};
