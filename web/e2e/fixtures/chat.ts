/** Conversations with the assistant: what the user asks, and what comes back. */
import { fixtureId } from "./atoms";
import {
  type ApiMocks,
  errorRes,
  type MockRequest,
  type MockResponse,
  pending,
  sse,
} from "./route-mock";
import { LIBRARY } from "./tracks";
import { OPERATION_ID, RUN_ID, workflowDetail } from "./workflows";

export const ASK = {
  lookup: "Which starred tracks have I played most?",
  create: "Make a playlist from those called Star Rotation",
  remove: "Delete my old Festival Prep playlist",
  draft: "Build a workflow that refreshes my weekly obsessions",
  sync: "Pull in my latest Last.fm plays",
  byMonth: "And how does that split by month? A table is easiest to read.",
  thanks: "Thanks",
  merge: "Merge the two copies of Glass Harbour",
  wide: "Compare them on everything you know",
} as const;

const starred = LIBRARY.filter((track) => track.preference === "star");

const LOOKUP_CALL = {
  id: "tool-1",
  name: "query_library",
  kind: "read",
} as const;

const LOOKUP_RESULT = {
  tracks: starred.map((track) => ({
    track_id: track.id,
    title: track.title,
    artists: track.artists.map((artist) => artist.name),
    album: track.album,
    isrc: track.isrc,
    preference: "star",
  })),
  count: starred.length,
};

const LOOKUP_REPLY =
  "**Glass Harbour** leads with 143 plays. Two more from *Mira Solene* follow it:\n\n- Mothlight\n- The Long Exhale";

const toolResult = (id: string, name: string, summary: object) => ({
  type: "tool_result",
  id,
  name,
  summary,
  is_error: false,
});

/** The frames of one tool call, from its start to its result. */
const toolCall = (
  call: { id: string; name: string; kind: string },
  summary: object,
) => [{ type: "tool_start", ...call }, toolResult(call.id, call.name, summary)];

/** The payload of `propose_action`, with the words that the dispatchers write. */
const proposal = (
  id: string,
  name: string,
  description: string,
  confirm_label: string,
  details: object,
) =>
  toolCall(
    { id, name, kind: "write" },
    {
      status: "pending_confirmation",
      action_id: `action-${id}`,
      description,
      confirm_label,
      details,
    },
  );

const reply = (text: string) => ({ type: "token", text });

const draft = workflowDetail().definition;
const draftTasks = draft.tasks ?? [];

const ANSWERS: Record<string, object[]> = {
  [ASK.lookup]: [...toolCall(LOOKUP_CALL, LOOKUP_RESULT), reply(LOOKUP_REPLY)],
  [ASK.create]: [
    reply("Here is the playlist, ready for you to approve."),
    ...proposal(
      "create",
      "manage_playlist",
      "Create playlist “Star Rotation”",
      "Create playlist",
      {
        operation: "create",
        name: "Star Rotation",
        description: "The starred tracks I play most",
        changes: [
          "It starts empty",
          "Its description is “The starred tracks I play most”",
        ],
      },
    ),
  ],
  [ASK.remove]: [
    reply("This one has 42 tracks and no link to Spotify."),
    ...proposal(
      "remove",
      "manage_playlist",
      "Delete playlist “Festival Prep”",
      "Delete playlist",
      {
        operation: "delete",
        playlist_id: fixtureId("playlist", 1),
        changes: ["It holds 42 tracks, which stay in your library"],
        severity: "destructive",
        warning: "You can't undo this.",
      },
    ),
  ],
  [ASK.merge]: [
    reply("They are the same recording, imported from two services."),
    ...proposal(
      "merge",
      "merge_tracks",
      "Merge “Glass Harbour - Remastered” into “Glass Harbour”",
      "Merge tracks",
      {
        operation: "merge",
        winner_id: LIBRARY[0].id,
        loser_id: LIBRARY[1].id,
        changes: [
          "“Glass Harbour” by Mira Solene is kept",
          "It takes over the plays, likes, playlist places and service matches of the other",
          "“Glass Harbour - Remastered” by Mira Solene is removed",
        ],
        severity: "destructive",
        warning: "You can't undo a merge.",
      },
    ),
  ],
  [ASK.wide]: [
    reply(
      "Here they are side by side.\n\n| Track | Artist | Album | Plays | Last played | Preference |\n|---|---|---|---|---|---|\n| Glass Harbour | Mira Solene | Tidewater | 143 | Aug 20 | star |\n| Night Bus to Anywhere | Paper Lanterns | Terminal Two | 88 | Aug 19 | star |\n| Mothlight | Mira Solene | Tidewater | 96 | Aug 19 | star |",
    ),
  ],
  [ASK.draft]: [
    reply("It starts from your liked tracks and keeps the 25 you play most."),
    ...toolCall(
      { id: "draft", name: "generate_workflow_def", kind: "read" },
      {
        status: "valid",
        workflow_def: draft,
        warnings: [],
        task_count: draftTasks.length,
      },
    ),
    ...proposal(
      "save",
      "save_workflow",
      `Create workflow “${draft.name}”`,
      "Save workflow",
      {
        mode: "create",
        name: draft.name,
        task_count: draftTasks.length,
        changes: [`It has ${draftTasks.length} steps`],
        definition: draft,
      },
    ),
  ],
  [ASK.byMonth]: [
    reply(
      "June was the peak.\n\n| Month | Plays | Top track |\n|---|---|---|\n| May | 61 | Mothlight |\n| June | 88 | Glass Harbour |\n| July | 54 | The Long Exhale |",
    ),
    {
      type: "code_start",
      id: "code-2",
      command: "by_month = Counter(p['played_at'][:7] for p in plays)",
    },
    {
      type: "code_result",
      id: "code-2",
      stdout: "{'2026-05': 61, '2026-06': 88, '2026-07': 54}",
      stderr: "",
      return_code: 0,
    },
  ],
  [ASK.thanks]: [
    reply("Any time. Want the same view for the tracks you have liked?"),
  ],
  [ASK.sync]: [
    reply("I can import everything since your last scrobble."),
    ...proposal(
      "sync",
      "import_data",
      "Import your Last.fm plays",
      "Start import",
      {
        operation: "import_data",
        source: "lastfm_history",
        username: "mira",
        limit: null,
        force: false,
        changes: ["It adds what is new", "The Last.fm account is “mira”"],
      },
    ),
  ],
};

const OUTCOMES: Record<string, object[]> = {
  "action-create": [reply("**Star Rotation** is in your playlists.")],
  "action-remove": [reply("**Festival Prep** is gone.")],
  "action-save": [reply("Saved. It runs whenever you start it.")],
  "action-sync": [
    toolResult("action-sync", "import_data", {
      status: "operation_started",
      operation_id: OPERATION_ID,
      run_id: RUN_ID,
      description: "Import your Last.fm plays",
    }),
    reply("The import is running. New plays show up as they arrive."),
  ],
};

interface ChatBody {
  messages: { role: string; content: string }[];
  confirmation?: { action_id: string; approved: boolean };
}

const frames = (events: object[]) => sse(events.map((data) => ({ data })));

const stream = (events: object[]) => frames([...events, { type: "done" }]);

/** Answer questions as usual, and confirmations with `outcome`. */
const chat = (
  outcome: (
    confirmation: NonNullable<ChatBody["confirmation"]>,
  ) => MockResponse,
): ApiMocks => ({
  "POST /chat": ({ body }: MockRequest) => {
    const { messages, confirmation } = body as ChatBody;
    if (confirmation) return outcome(confirmation);
    return stream(ANSWERS[messages.at(-1)?.content ?? ""] ?? []);
  },
});

export const chatMocks = chat(({ action_id, approved }) =>
  stream(approved ? OUTCOMES[action_id] : [reply("Nothing was changed.")]),
);

export const chatStates = {
  thinking: { "POST /chat": pending() },
  error: {
    "POST /chat": errorRes(
      429,
      "RATE_LIMIT_EXCEEDED",
      "Too many requests. Please wait a minute and try again.",
    ),
  },
  /** The server took the confirmation and has not answered. */
  confirmationHeld: chat(pending),
  confirmationExpired: chat(() =>
    errorRes(
      409,
      "ACTION_EXPIRED",
      "This action has expired. Please try again.",
    ),
  ),
  confirmationFailed: chat(() =>
    errorRes(
      422,
      "TOOL_EXECUTION_ERROR",
      "The playlist operation is no longer valid: a playlist named 'Star Rotation' exists.",
    ),
  ),
} satisfies Record<string, ApiMocks>;

/** The start of a reply. The rest never comes, so the page keeps streaming. */
export const HALF_REPLY = frames([
  reply("Let me look at your starred tracks and how often each one"),
  ...toolCall(LOOKUP_CALL, LOOKUP_RESULT),
  { type: "tool_start", id: "tool-9", name: "query_plays", kind: "read" },
  {
    type: "code_start",
    id: "code-1",
    command:
      "plays = await query_plays(view='top_tracks', limit=50)\nstarred = [t for t in plays['tracks'] if t['preference'] == 'star']",
  },
]);

/** Questions that take turns, for a conversation of any length. */
export const longTalk = (questions: number): string[] =>
  Array.from(
    { length: questions },
    (_, i) => [ASK.lookup, ASK.byMonth, ASK.thanks][i % 3],
  );
