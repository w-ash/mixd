/**
 * Workflow fixtures: the payload factories, a populated list with its runs and
 * schedules, and the SSE frames of a run.
 */
import type {
  ConfigFieldSchema,
  NodeTypeInfoSchema,
  ScheduleListItem,
  ScheduleListResponse,
  WorkflowDetailSchema,
  WorkflowRunDetailSchema,
  WorkflowRunSummarySchema,
  WorkflowSummarySchema,
  WorkflowTaskDefSchemaOutput,
  WorkflowTemplateSchema,
  WorkflowVersionSchema,
} from "../../src/api/generated/model";
import { formatArtists } from "../../src/lib/format";
import type { SSEEventPayloads } from "../../src/lib/sse-types";
import type { PlaylistChanges } from "../../src/lib/workflow-config";
import { daysAgo, fixtureId, hoursAgo } from "./atoms";
import {
  type ApiMocks,
  errorRes,
  json,
  type Mock,
  paged,
  type SSEFrame,
} from "./route-mock";
import { LIBRARY } from "./tracks";

export const WF_A = fixtureId("workflow", 1);
export const WF_B = fixtureId("workflow", 2);
export const RUN_ID = fixtureId("run", 1);
export const OPERATION_ID = "op-e2e-1";

/** `run_accepted` → one `node_status` per node → `complete`. */
export function runToCompletion(nodeIds: string[]): SSEFrame[] {
  const frame = <K extends keyof SSEEventPayloads>(
    event: K,
    data: Partial<SSEEventPayloads[K]>,
  ): SSEFrame => ({ event, data });

  return [
    frame("run_accepted", { run_id: RUN_ID }),
    ...nodeIds.map((nodeId, index) =>
      frame("node_status", {
        node_id: nodeId,
        node_type: "source.preferred_tracks",
        status: "completed",
        execution_order: index + 1,
        total_nodes: nodeIds.length,
        duration_ms: 120,
        output_track_count: 42,
      }),
    ),
    frame("complete", { final_status: "completed" }),
  ];
}

// ─── Workflow payloads ───────────────────────────────────────────────────────

/** A six-step pipeline: one node of each kind that a linear workflow uses. */
const TASKS: WorkflowTaskDefSchemaOutput[] = [
  { id: "liked", type: "source.preferred_tracks", config: {}, upstream: [] },
  {
    id: "plays",
    type: "enricher.play_history",
    config: { metrics: ["total_plays", "last_played_dates"] },
    upstream: ["liked"],
  },
  {
    id: "forgotten",
    type: "filter.by_play_history",
    config: { min_plays: 3, not_played_in_days: 180 },
    upstream: ["plays"],
  },
  {
    id: "most_played",
    type: "sorter.by_play_history",
    config: { reverse: true },
    upstream: ["forgotten"],
  },
  {
    id: "top_25",
    type: "selector.limit_tracks",
    config: { count: 25, method: "first" },
    upstream: ["most_played"],
  },
  {
    id: "save",
    type: "destination.create_playlist",
    config: { name: "Hidden Gems", connector: "spotify" },
    upstream: ["top_25"],
  },
];

export function workflowSummary(
  overrides: Partial<WorkflowSummarySchema> = {},
): WorkflowSummarySchema {
  return {
    id: WF_A,
    name: "Weekly Obsessions",
    description: "Heavy rotation, refreshed weekly",
    definition_version: 1,
    task_count: TASKS.length,
    node_types: TASKS.map((task) => task.type),
    created_at: daysAgo(110),
    updated_at: daysAgo(3),
    last_run: null,
    successful_run_count: 0,
    ...overrides,
  };
}

export function workflowDetail(
  overrides: Partial<WorkflowDetailSchema> = {},
): WorkflowDetailSchema {
  const summary = workflowSummary(overrides);
  return {
    ...summary,
    definition: {
      id: "weekly_obsessions",
      name: summary.name,
      description: summary.description ?? "",
      version: "1.0",
      tasks: TASKS,
    },
    ...overrides,
  };
}

export function activeRun(
  overrides: Partial<WorkflowRunSummarySchema> = {},
): WorkflowRunSummarySchema {
  return {
    id: RUN_ID,
    workflow_id: WF_A,
    run_number: 5,
    status: "running",
    definition_version: 1,
    operation_id: OPERATION_ID,
    started_at: hoursAgo(2),
    ...overrides,
  };
}

/** The run page's payload. It has no nodes or output until the run makes them. */
export function runDetail(
  overrides: Partial<WorkflowRunDetailSchema> = {},
): WorkflowRunDetailSchema {
  return {
    ...activeRun(),
    definition_snapshot: workflowDetail().definition,
    output_tracks: [],
    metric_columns: [],
    nodes: [],
    ...overrides,
  };
}

// ─── Populated lists ─────────────────────────────────────────────────────────

const completedRun = {
  id: RUN_ID,
  run_number: 5,
  status: "completed",
  definition_version: 1,
  completed_at: hoursAgo(2),
  output_track_count: 25,
} as const;

const WORKFLOWS: WorkflowSummarySchema[] = [
  workflowSummary({ last_run: completedRun, successful_run_count: 14 }),
  workflowSummary({
    id: WF_B,
    name: "Deep Cuts",
    description: null,
    updated_at: daysAgo(9),
    last_run: { ...completedRun, status: "failed", output_track_count: null },
    successful_run_count: 3,
  }),
  workflowSummary({
    id: fixtureId("workflow", 3),
    name: "Starred but Not Played Since the Clocks Went Back, Sorted by How Much I Used to Love Them",
    description:
      "Everything starred, minus anything heard this season, ordered by lifetime plays and capped at two hours.",
    updated_at: daysAgo(31),
    last_run: { ...completedRun, status: "running" },
    successful_run_count: 128,
  }),
  workflowSummary({
    id: fixtureId("workflow", 4),
    name: "Common Ground",
    description: "Tracks that two playlists share.",
    updated_at: daysAgo(64),
    last_run: { ...completedRun, status: "cancelled" },
  }),
  workflowSummary({
    id: fixtureId("workflow", 5),
    name: "New Draft",
    description: null,
    task_count: 1,
    node_types: ["source.preferred_tracks"],
    updated_at: daysAgo(200),
  }),
];

const schedule = (
  n: number,
  overrides: Partial<ScheduleListItem>,
): ScheduleListItem => ({
  id: fixtureId("schedule", n),
  target_type: "workflow",
  workflow_id: WF_A,
  sync_target: null,
  schedule_type: "weekly",
  hour: 6,
  minute: 0,
  day_of_week: 0,
  interval_minutes: null,
  timezone: "UTC",
  status: "enabled",
  next_run_at: daysAgo(-4),
  last_run_at: daysAgo(3),
  last_run_status: "completed",
  last_error: null,
  consecutive_failures: 0,
  run_count: 14,
  target_label: "Weekly Obsessions",
  ...overrides,
});

const SCHEDULES: ScheduleListItem[] = [
  schedule(1, {}),
  schedule(2, {
    workflow_id: WF_B,
    target_label: "Deep Cuts",
    schedule_type: "daily",
    day_of_week: null,
    next_run_at: daysAgo(-1),
    last_run_status: "failed",
    last_error: "Spotify token expired.",
    consecutive_failures: 2,
  }),
  schedule(3, {
    target_type: "sync",
    workflow_id: null,
    sync_target: "lastfm:plays",
    target_label: "Last.fm plays",
    schedule_type: "daily",
    day_of_week: null,
    next_run_at: daysAgo(-0.75),
    last_run_at: hoursAgo(6),
  }),
];

/** The API answers 404 for a target that has no schedule. */
const syncSchedule: Mock = ({ params }) => {
  const found = SCHEDULES.find((s) => s.sync_target === params.target_id);
  return found ? json(found) : errorRes(404, "NOT_FOUND", "No schedule");
};

const RUNS: WorkflowRunSummarySchema[] = (
  ["completed", "failed", "completed", "cancelled", "completed"] as const
).map((status, i) =>
  activeRun({
    id: fixtureId("run", i + 1),
    run_number: 5 - i,
    status,
    operation_id: null,
    started_at: daysAgo(i * 7 + 0.1),
    completed_at: daysAgo(i * 7),
    duration_ms: 8_400 + i * 1_300,
    output_track_count: status === "completed" ? 25 - i : null,
    error_message:
      status === "failed" ? "Spotify returned 502 for 3 of 12 batches." : null,
  }),
);

const PLAYLIST_CHANGES: PlaylistChanges = {
  open_url: "https://open.example/playlist/1",
  tracks_added: [
    {
      track_id: fixtureId("track", 1),
      title: "Saltmarsh",
      artists: "Halden Fjord",
    },
    {
      track_id: fixtureId("track", 2),
      title: "Second Sleep",
      artists: "Odessa Vane",
    },
  ],
  tracks_removed: [
    { track_id: fixtureId("track", 3), title: "Gravel", artists: "Cal Merrow" },
  ],
  tracks_missing: [
    {
      track_id: fixtureId("track", 4),
      title: "Untitled Demo (rough mix)",
      artists: "Halden Fjord",
    },
  ],
  tracks_missing_total: 1,
  tracks_unanswered: [
    {
      track_id: fixtureId("track", 5),
      title: "Low Tide",
      artists: "Mirela Costa",
    },
  ],
  tracks_unanswered_total: 1,
  tracks_added_total: 6,
  tracks_removed_total: 1,
  tracks_moved: 9,
  playlist_id: fixtureId("playlist", 5),
  connector: "spotify",
};

/** How many tracks leave each step of {@link TASKS}. */
const STEP_OUTPUT = [640, 640, 71, 71, 25, 25];

const COMPLETED_RUN = runDetail({
  ...RUNS[0],
  nodes: TASKS.map((task, i) => ({
    id: `node-${i + 1}`,
    node_id: task.id,
    node_type: task.type,
    status: "completed",
    started_at: hoursAgo(2),
    completed_at: hoursAgo(2),
    duration_ms: 240 + i * 610,
    input_track_count: i === 0 ? null : STEP_OUTPUT[i - 1],
    output_track_count: STEP_OUTPUT[i],
    execution_order: i + 1,
    node_details:
      task.id === "save" ? { playlist_changes: PLAYLIST_CHANGES } : null,
  })),
  metric_columns: ["total_plays"],
  output_tracks: LIBRARY.map((track) => ({
    title: track.title,
    artists: formatArtists(track.artists),
    metrics: { total_plays: track.total_plays },
  })),
});

/** A run whose output carries more metrics than a narrow table can show. */
export const manyMetricsRun = runDetail({
  ...COMPLETED_RUN,
  metric_columns: [
    "total_plays",
    "lastfm_user_playcount",
    "lastfm_global_playcount",
    "lastfm_listeners",
    "spotify_popularity",
  ],
  output_tracks: LIBRARY.map((track, i) => ({
    title: track.title,
    artists: formatArtists(track.artists),
    metrics: {
      total_plays: track.total_plays,
      lastfm_user_playcount: track.total_plays,
      lastfm_global_playcount: 4_812_330 + i * 91_007,
      lastfm_listeners: 612_045 + i * 7_919,
      spotify_popularity: 71 - i,
    },
  })),
});

const VERSIONS: WorkflowVersionSchema[] = [2, 1].map((version) => ({
  id: `version-${version}`,
  workflow_id: WF_A,
  version,
  definition: workflowDetail().definition,
  created_at: daysAgo(40 - version * 10),
  change_summary: version === 2 ? "Raised the limit to 25 tracks" : null,
}));

const NODE_TYPES: NodeTypeInfoSchema[] = [
  ["source.preferred_tracks", "source", "Tracks you liked on a service"],
  ["source.playlist", "source", "Every track in one playlist"],
  ["enricher.play_history", "enricher", "Add play counts and dates"],
  ["filter.by_play_history", "filter", "Keep tracks by plays or recency"],
  ["filter.by_preference", "filter", "Keep tracks by rating"],
  ["sorter.by_play_history", "sorter", "Order by plays or recency"],
  ["selector.limit_tracks", "selector", "Keep the first or last N tracks"],
  ["combiner.merge_playlists", "combiner", "Join several track lists"],
  ["destination.create_playlist", "destination", "Save as a new playlist"],
].map(([type, category, description]) => ({
  type,
  category: category as NodeTypeInfoSchema["category"],
  description,
  input_type: category === "source" ? null : "tracklist",
  output_type: category === "destination" ? "playlist_id" : "tracklist",
  config_fields: [],
}));

const field = (
  overrides: Pick<ConfigFieldSchema, "key" | "label" | "field_type"> &
    Partial<ConfigFieldSchema>,
): ConfigFieldSchema => ({ required: false, options: [], ...overrides });

/** Its last step adds songs to a playlist on Apple Music. */
export const appleStep: ApiMocks = {
  "GET /workflows/{workflow_id}": json({
    ...workflowDetail(),
    definition: {
      ...workflowDetail().definition,
      tasks: [
        ...TASKS.slice(0, -1),
        {
          id: "save",
          type: "destination.update_playlist",
          config: { connector: "apple", append: true },
          upstream: ["top_25"],
        },
      ],
    },
  }),
  "GET /workflows/nodes": json([
    ...NODE_TYPES,
    {
      type: "destination.update_playlist",
      category: "destination",
      description: "Add to a playlist, or replace it",
      input_type: "tracklist",
      output_type: "playlist_id",
      config_fields: [
        field({
          key: "playlist_id",
          label: "Target Playlist",
          field_type: "string",
          required: true,
          description:
            "The link or the ID of a playlist on the service, or the ID of one in Mixd",
          placeholder: "Paste a link or an ID",
        }),
        field({
          key: "connector",
          label: "Service",
          field_type: "select",
          description:
            "Which service the playlist ID belongs to (leave empty for local)",
          options: [
            { value: "apple", label: "Apple Music" },
            { value: "spotify", label: "Spotify" },
          ],
        }),
        field({
          key: "append",
          label: "Append Mode",
          field_type: "boolean",
          description:
            "Add the tracks that are not there yet, and leave the rest. Some services can only do this.",
          default: false,
        }),
        field({
          key: "max_new_songs",
          label: "Most new songs",
          field_type: "number",
          description:
            "Only for a service that can't remove songs. A run that would add more adds none and says so, because you would have to take them out by hand.",
          default: 100,
          min: 1,
          visible_when: { connector: ["apple"] },
        }),
      ],
    },
  ] satisfies NodeTypeInfoSchema[]),
};

/** The last step makes a playlist where the user can choose to have a link. */
export const publicStep: ApiMocks = {
  "GET /workflows/{workflow_id}": json({
    ...workflowDetail(),
    definition: {
      ...workflowDetail().definition,
      tasks: [
        ...TASKS.slice(0, -1),
        {
          id: "save",
          type: "destination.create_playlist",
          config: { name: "Hidden Gems {date}", connector: "apple" },
          upstream: ["top_25"],
        },
      ],
    },
  }),
  "GET /workflows/nodes": json([
    ...NODE_TYPES.filter(({ type }) => type !== "destination.create_playlist"),
    {
      type: "destination.create_playlist",
      category: "destination",
      description: "Make a new playlist",
      input_type: "tracklist",
      output_type: "playlist_id",
      config_fields: [
        field({
          key: "name",
          label: "Name",
          field_type: "string",
          required: true,
        }),
        field({
          key: "connector",
          label: "Service",
          field_type: "select",
          options: [
            { value: "apple", label: "Apple Music" },
            { value: "spotify", label: "Spotify" },
          ],
        }),
        field({
          key: "public",
          label: "Public, with a link",
          field_type: "boolean",
          description:
            "A public playlist shows on your Apple Music profile and in search, with your name. Only a public one has a link.",
          default: false,
          visible_when: { connector: ["apple"] },
        }),
      ],
    },
  ] satisfies NodeTypeInfoSchema[]),
};

const TEMPLATES: WorkflowTemplateSchema[] = [
  {
    id: "hidden_gems",
    name: "Hidden Gems",
    description: "Loved once, not played in six months.",
    task_count: 6,
    node_types: TASKS.map((task) => task.type),
  },
  {
    id: "current_obsessions",
    name: "Current Obsessions",
    description: "What you play most right now.",
    task_count: 4,
    node_types: ["source.preferred_tracks", "enricher.play_history"],
  },
];

export const workflowMocks: ApiMocks = {
  "GET /workflows": paged(WORKFLOWS),
  "GET /workflows/active-runs": paged([]),
  "GET /workflows/nodes": json(NODE_TYPES),
  "GET /workflows/templates": json(TEMPLATES),
  "GET /workflows/{workflow_id}": json(
    workflowDetail({ last_run: completedRun, successful_run_count: 14 }),
  ),
  "GET /workflows/{workflow_id}/runs": paged(RUNS, { limit: 20 }),
  "GET /workflows/{workflow_id}/runs/{run_id}": json(COMPLETED_RUN),
  "GET /workflows/{workflow_id}/schedule": json(SCHEDULES[0]),
  "GET /workflows/{workflow_id}/versions": json(VERSIONS),
  "GET /sync/schedules/{target_id}": syncSchedule,
  "GET /schedules": json({ data: SCHEDULES } satisfies ScheduleListResponse),
};
