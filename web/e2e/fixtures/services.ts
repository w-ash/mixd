/** Connected services, and what the Settings pages show about them. */
import type {
  AssignmentPreviewResponse,
  AssignmentSchema,
  CheckpointStatusSchema,
  ConnectorMetadataSchema,
  ImportQueueEntrySchema,
  ImportQueueResponse,
  OperationRunDetailSchema,
  OperationRunListResponse,
  OperationRunSummarySchema,
  PlayPollingResponse,
  SyncTargetListResponse,
} from "../../src/api/generated/model";
import type { AssignmentListResponse } from "../../src/api/generated/model/assignmentListResponse";
import {
  makeConnectorMetadata,
  makeSyncTarget,
} from "../../src/test/factories";
import { daysAgo, fixtureId, hoursAgo } from "./atoms";
import { COVER } from "./playlists";
import { type ApiMocks, errorRes, json, pending, sse } from "./route-mock";
import { WF_A } from "./workflows";

const CONNECTORS: ConnectorMetadataSchema[] = [
  makeConnectorMetadata({
    name: "spotify",
    status: "connected",
    account_name: "listener",
    last_synced_at: hoursAgo(3),
  }),
  makeConnectorMetadata({
    name: "lastfm",
    status: "connected",
    account_name: "listener_fm",
    last_synced_at: hoursAgo(9),
  }),
  makeConnectorMetadata({
    name: "apple",
    status: "needs_reauth",
    account_name: "listener",
  }),
  makeConnectorMetadata({ name: "tidal" }),
  makeConnectorMetadata({ name: "discogs" }),
  makeConnectorMetadata({ name: "musicbrainz" }),
];

const SYNC_TARGETS: SyncTargetListResponse = {
  data: [
    makeSyncTarget({
      id: "apple:likes",
      label: "Apple Music likes",
      service: "apple",
      kind: "likes",
      note: "Apple Music doesn't say when you liked a song, so a like gets the time of the import that brings it.",
    }),
    makeSyncTarget({
      id: "apple:likes_export",
      label: "Likes to Apple Music",
      service: "apple",
      kind: "likes_export",
      note: "Apple Music also adds each song to your library when mixd likes it there, and you can only remove it there by hand. A song that Apple says you dislike is left alone.",
    }),
    makeSyncTarget({
      id: "apple:plays",
      label: "Apple Music plays",
      service: "apple",
      self_managed: true,
    }),
    makeSyncTarget({
      id: "lastfm:likes_export",
      label: "Likes to Last.fm",
      kind: "likes_export",
    }),
    makeSyncTarget({ modes: ["incremental", "full"] }),
    makeSyncTarget({
      id: "spotify:likes",
      label: "Spotify likes",
      service: "spotify",
      kind: "likes",
    }),
    makeSyncTarget({
      id: "spotify:likes_export",
      label: "Likes to Spotify",
      service: "spotify",
      kind: "likes_export",
    }),
    makeSyncTarget({
      id: "spotify:playlist_rules",
      label: "Spotify playlist rules",
      service: "spotify",
      kind: "playlist_rules",
    }),
    makeSyncTarget({
      id: "apple:playlist_rules",
      label: "Apple Music playlist rules",
      service: "apple",
      kind: "playlist_rules",
    }),
    makeSyncTarget({
      id: "spotify:plays",
      label: "Spotify plays",
      service: "spotify",
      note: "Spotify keeps only your 50 latest plays, so sync often. Older plays come from Last.fm or from a data export, and the same play is never counted twice.",
      self_managed: true,
    }),
  ],
};

const CHECKPOINTS: CheckpointStatusSchema[] = [
  {
    target: "spotify:plays",
    last_sync_timestamp: hoursAgo(3),
    has_previous_sync: true,
    last_polled_at: hoursAgo(0.2),
    effective_interval_seconds: 1_800,
    poll_health: "healthy",
  },
  {
    target: "lastfm:plays",
    last_sync_timestamp: hoursAgo(9),
    has_previous_sync: true,
  },
  {
    target: "spotify:likes",
    last_sync_timestamp: daysAgo(2),
    has_previous_sync: true,
    local_count: 4_190,
    remote_total: 4_212,
  },
  {
    target: "lastfm:likes_export",
    last_sync_timestamp: null,
    has_previous_sync: false,
    unsent_count: 312,
    to_take_back_count: 4,
  },
  {
    target: "spotify:likes_export",
    last_sync_timestamp: hoursAgo(5),
    has_previous_sync: true,
    unsent_count: 18,
    to_take_back_count: 0,
  },
  {
    target: "spotify:playlist_rules",
    last_sync_timestamp: hoursAgo(5),
    has_previous_sync: true,
  },
  {
    target: "apple:likes_export",
    last_sync_timestamp: null,
    has_previous_sync: false,
    unsent_count: 4_190,
    to_take_back_count: 12,
  },
];

// ─── Playlist rules ──────────────────────────────────────────────────────────

const RATED_PLAYLISTS = [
  "The Best Ones",
  "The Best Ones, 2025",
  "The Best Ones, 2024",
  "Songs I Would Save From a Fire, With an Unreasonably Long Name",
  "Wedding Shortlist",
  "Desert Island",
  "Sunday Records",
];

const rule = (
  n: number,
  playlist_name: string,
  overrides: Partial<AssignmentSchema> = {},
): AssignmentSchema => ({
  id: fixtureId("assignment", n),
  connector_name: "spotify",
  connector_playlist_id: fixtureId("playlist", n),
  playlist_name,
  image_url: n % 3 === 0 ? null : COVER,
  action_type: "set_preference",
  action_value: "star",
  song_count: 12 * n + 3,
  last_run_at: hoursAgo(5),
  accessible: true,
  ...overrides,
});

const RULES: AssignmentSchema[] = [
  ...RATED_PLAYLISTS.map((name, i) => rule(i + 1, name)),
  rule(8, "To Listen", {
    action_value: "hmm",
    last_run_at: null,
    song_count: 0,
  }),
  rule(9, "Long Drives", {
    action_type: "add_tag",
    action_value: "context:driving",
    unreadable_since: daysAgo(6),
  }),
  rule(10, "An Old Shared One", {
    action_type: "add_tag",
    action_value: "context:driving",
    accessible: false,
  }),
];

/** The export of likes can't say what waits, because the counts don't load. */
export const noCounts: ApiMocks = {
  "GET /imports/checkpoints": errorRes(
    400,
    "BAD_REQUEST",
    "The request failed",
  ),
};

/** A new rating rule takes the place of two others. */
export const replacedRules: ApiMocks = {
  "POST /playlist-assignments/preview": json({
    replaces: RULES.slice(0, 2).map((r) => ({
      connector_playlist_id: r.connector_playlist_id,
      playlist_name: r.playlist_name,
      action_value: r.action_value,
    })),
    song_count: 42,
  } satisfies AssignmentPreviewResponse),
};

export const noRules: ApiMocks = {
  "GET /playlist-assignments": json({
    data: [],
  } satisfies AssignmentListResponse),
};

// ─── Spotify export queue ────────────────────────────────────────────────────

/** One export file. */
const queueEntry = (
  position: number,
  overrides: Partial<ImportQueueEntrySchema> = {},
): ImportQueueEntrySchema => ({
  filename: `Streaming_History_Audio_${2014 + position}_${position}.json`,
  position,
  status: "queued",
  operation_id: null,
  run_id: null,
  size_bytes: 4_000_000,
  started_at: null,
  settled_at: null,
  counts: null,
  ...overrides,
});

const settled = (
  position: number,
  plays: number,
  overrides: Partial<ImportQueueEntrySchema> = {},
): ImportQueueEntrySchema =>
  queueEntry(position, {
    status: "complete",
    operation_id: `op-${position}`,
    run_id: `run-${position}`,
    started_at: hoursAgo(0.5 - position * 0.05),
    settled_at: hoursAgo(0.45 - position * 0.05),
    counts: { track_plays: plays },
    ...overrides,
  });

const failedEntry = settled(2, 0, {
  status: "error",
  counts: { error_message: "malformed JSON at line 8814" },
});

const queue = (entries: ImportQueueEntrySchema[] | null): ApiMocks => ({
  "GET /imports/spotify/history/queue": json({
    queue: entries && {
      queue_id: "queue-1",
      operation_id: "drain-op",
      started_at: hoursAgo(0.5),
      entries,
    },
  } satisfies ImportQueueResponse),
});

/** The keys are state names in the page audit. */
export const queueStates = {
  fresh: queue([queueEntry(0), queueEntry(1), queueEntry(2)]),
  "mid-drain": queue([
    settled(0, 14_208),
    settled(1, 11_940),
    failedEntry,
    settled(3, 0, { status: "running", settled_at: null, counts: null }),
    queueEntry(4),
    queueEntry(5),
  ]),
  "drained-with-failure": queue([
    settled(0, 14_208),
    settled(1, 11_940),
    failedEntry,
    settled(3, 9_120),
    settled(4, 7_400),
    settled(5, 7_400),
  ]),
} satisfies Record<string, ApiMocks>;

// ─── Activity ────────────────────────────────────────────────────────────────

const run = (
  n: number,
  overrides: Partial<OperationRunSummarySchema>,
): OperationRunSummarySchema => ({
  id: fixtureId("operation", n),
  operation_id: `op-history-${n}`,
  operation_type: "sync:lastfm:plays",
  started_at: hoursAgo(n * 19),
  ended_at: hoursAgo(n * 19 - 0.1),
  status: "complete",
  counts: { track_plays: 212, connector_plays: 230 },
  retryable: false,
  initiated_by: "user",
  issue_count: 0,
  touched: [],
  ...overrides,
});

const OPERATION_RUNS: OperationRunSummarySchema[] = [
  run(1, { trigger_detail: "web", operation_type: "sync:spotify:plays" }),
  run(2, {
    status: "partial",
    operation_type: "sync:spotify:likes",
    counts: { imported: 118, already_liked: 4_072 },
    issue_count: 2,
    retryable: true,
  }),
  run(3, {
    status: "error",
    operation_type: "import_connector_playlists",
    counts: {},
    issue_count: 1,
  }),
  run(4, { initiated_by: "assistant" }),
  run(5, { status: "cancelled", operation_type: "artist_minting" }),
  run(6, { operation_type: "import_play_file" }),
  run(7, {
    operation_type: "workflow_run",
    counts: { output_track_count: 48 },
    workflow: {
      workflow_id: WF_A,
      name: "Late Night Rotation",
      run_number: 12,
    },
  }),
  run(8, { operation_type: "sync:lastfm:plays", initiated_by: "schedule" }),
];

const PARTIAL_RUN: OperationRunDetailSchema = {
  ...OPERATION_RUNS[1],
  issues: [
    { track: "Untitled Demo 4 — Wren Okafor", reason: "no_match" },
    { track: "Copper Wire — Static Orchard", reason: "rate_limited" },
  ],
};

export const PARTIAL_RUN_ID = PARTIAL_RUN.id;

/** An import in flight at the top of the list. */
export const runningActivity: ApiMocks = {
  "GET /operation-runs": ({ query }) => {
    const running = run(0, {
      operation_type: "sync:lastfm:plays",
      operation_id: "op-import",
      started_at: hoursAgo(0.1),
      ended_at: null,
      status: "running",
      counts: {},
    });
    return json({
      data: query.get("status") ? [running] : [running, ...OPERATION_RUNS],
      limit: 20,
      next_cursor: null,
    } satisfies OperationRunListResponse);
  },
  "GET /operations/{operation_id}/progress": sse([
    {
      event: "progress",
      data: {
        current: 187,
        total: 500,
        message: "Fetching scrobbles from Last.fm",
        completion_percentage: 37.4,
      },
    },
  ]),
};

export const serviceMocks: ApiMocks = {
  ...queue(null),
  "GET /health": json({ status: "ok", version: "0.0.0" }),
  "GET /assistant/status": json({ connected: true, source: "user" }),
  "GET /connectors": json(CONNECTORS),
  // Held: an answer makes the page run Apple's own script with a false token.
  "GET /connectors/apple/musickit-config": pending(),
  "GET /connectors/{service}/play-polling": json({
    enabled: true,
    interval_minutes: 30,
    next_run_at: hoursAgo(-0.3),
  } satisfies PlayPollingResponse),
  "GET /imports/checkpoints": json(CHECKPOINTS),
  "GET /sync/targets": json(SYNC_TARGETS),
  "GET /playlist-assignments": json({
    data: RULES,
  } satisfies AssignmentListResponse),
  "POST /playlist-assignments/preview": json({
    replaces: [],
    song_count: 0,
  } satisfies AssignmentPreviewResponse),
  // A running operation's stream stays open.
  "GET /operations/{operation_id}/progress": pending(),
  // The app-wide badge asks for `status=running`: no run is, so it stays hidden.
  "GET /operation-runs": ({ query }) => {
    const status = query.get("status");
    return json({
      data: OPERATION_RUNS.filter((r) => !status || r.status === status),
      limit: 20,
      next_cursor: null,
    } satisfies OperationRunListResponse);
  },
  "GET /operation-runs/{run_id}": json(PARTIAL_RUN),
};
