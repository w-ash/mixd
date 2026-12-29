/**
 * Playlist Detail: the endpoints behind each state of the page and its sync
 * dialog. The rest of the API comes from the populated app.
 */
import type {
  ConnectorLinkBriefSchema,
  PlaylistDetailSchema,
  PlaylistEntrySchema,
  PlaylistLinkSchema,
  SyncPreviewResponse,
} from "../../src/api/generated/model";
import { getConnectorLabel } from "../../src/lib/connector-brand";
import { formatDirectionLabel } from "../../src/lib/sync-direction";
import { makePlaylistDetail } from "../../src/test/factories";
import { daysAgo, fixtureId } from "./atoms";
import { PLAYLISTS } from "./playlists";
import {
  type ApiMocks,
  errorRes,
  json,
  type MockResponse,
  paged,
  pending,
} from "./route-mock";
import { catalogTrack } from "./tracks";

// ─── Atoms ───────────────────────────────────────────────────────────────────

/** `count` resolved entries. The tracks are distinct at any size. */
export const makeEntries = (count: number): PlaylistEntrySchema[] =>
  Array.from({ length: count }, (_, i) => ({
    id: fixtureId("entry", i + 1),
    position: i + 1,
    track: catalogTrack(i),
    added_at: daysAgo(100 + i),
    is_resolved: true,
  }));

/** The same entry with no canonical match: a title, but no track id. */
const unresolved = (
  entry: PlaylistEntrySchema,
  title: string,
): PlaylistEntrySchema => ({
  ...entry,
  track: {
    id: null,
    title,
    artists: [{ name: "Unknown artist" }],
    album: null,
    duration_ms: null,
  },
  is_resolved: false,
});

function makeLink(
  overrides: Partial<PlaylistLinkSchema> = {},
): PlaylistLinkSchema {
  const direction = overrides.sync_direction === "push" ? "push" : "pull";
  const connector = overrides.connector_name ?? "spotify";
  return {
    id: "lnk_fixture",
    connector_name: connector,
    connector_playlist_identifier: "5FxRoadtripMix00000001",
    connector_playlist_name: "Roadtrip Mix",
    sync_direction: direction,
    direction_label: formatDirectionLabel(
      direction,
      getConnectorLabel(connector),
    ),
    sync_status: "never_synced",
    last_synced: null,
    last_sync_error: null,
    last_sync_tracks_added: null,
    last_sync_tracks_removed: null,
    last_sync_tracks_unmatched: null,
    ...overrides,
  };
}

function briefFromLink(link: PlaylistLinkSchema): ConnectorLinkBriefSchema {
  return {
    connector_name: link.connector_name,
    sync_direction: link.sync_direction,
    sync_status: link.sync_status,
  };
}

function makePreview(
  overrides: Partial<SyncPreviewResponse> = {},
): SyncPreviewResponse {
  return {
    tracks_to_add: 0,
    tracks_to_remove: 0,
    tracks_unchanged: 0,
    direction: "pull",
    direction_label: formatDirectionLabel("pull", "Spotify"),
    connector_name: "spotify",
    playlist_name: "Roadtrip Mix",
    has_comparison_data: true,
    safety_flagged: false,
    confirm_token: "tok_fixture",
    ...overrides,
  };
}

// ─── Composite shorthands ────────────────────────────────────────────────────

const SIX_ENTRIES = makeEntries(6);

/** A playlist with these links and entries. */
export function playlistDetail(
  links: PlaylistLinkSchema[] = [],
  entries = SIX_ENTRIES,
  overrides: Partial<PlaylistDetailSchema> = {},
): ApiMocks {
  return {
    "GET /playlists/{playlist_id}": json(
      makePlaylistDetail({
        ...PLAYLISTS[0],
        track_count: entries.length,
        connector_links: links.map(briefFromLink),
        entries,
        ...overrides,
      }),
    ),
    // The endpoint's own default returns the whole playlist.
    "GET /playlists/{playlist_id}/tracks": paged(entries, { limit: 10_000 }),
    "GET /playlists/{playlist_id}/links": json(links),
  };
}

const SYNCED = { sync_status: "synced", last_synced: daysAgo(4) };

/** One link, and the preview that the sync dialog shows for it. */
const syncDialog = (
  preview: MockResponse,
  link: Partial<PlaylistLinkSchema> = SYNCED,
): ApiMocks => ({
  ...playlistDetail([makeLink(link)]),
  "GET /playlists/{playlist_id}/links/{link_id}/sync/preview": preview,
});

// ─── States ──────────────────────────────────────────────────────────────────

export const playlistDetailMocks = playlistDetail([
  makeLink({ ...SYNCED, open_url: "https://open.example/playlist/1" }),
]);

export const LONG_NAME =
  "Songs to Play While Watching the City Lights Blur Past at 2 A.M. — Vol. III";

// The keys below are state names in the page audit.

export const pageStates = {
  "not-found": {
    "GET /playlists/{playlist_id}": errorRes(
      404,
      "NOT_FOUND",
      "Playlist not found",
    ),
  },
  empty: playlistDetail([], [], { description: null }),
  "tracks-loading": {
    ...playlistDetail(),
    "GET /playlists/{playlist_id}/tracks": pending(),
  },
  "long-name": playlistDetail([makeLink(SYNCED)], SIX_ENTRIES, {
    name: LONG_NAME,
    description:
      "An overlong, deliberately verbose description to stress-test wrapping, truncation, and the header's vertical rhythm across viewports and themes.",
  }),
  "unresolved-tracks": playlistDetail(
    [],
    SIX_ENTRIES.map((entry, i) => {
      if (i === 2) return unresolved(entry, "Untitled Demo (rough mix)");
      if (i === 4) return unresolved(entry, "Live at the Roundhouse 1979");
      return entry;
    }),
  ),
} satisfies Record<string, ApiMocks>;

/** Linked Services: sync status × direction × last results. */
export const linkStates = {
  none: playlistDetail(),
  "never-synced-pull": playlistDetail([makeLink({ sync_direction: "pull" })]),
  "never-synced-push": playlistDetail([makeLink({ sync_direction: "push" })]),
  synced: playlistDetail([
    makeLink({
      ...SYNCED,
      last_sync_tracks_added: 4,
      last_sync_tracks_removed: 1,
    }),
  ]),
  syncing: playlistDetail([makeLink({ sync_status: "syncing" })]),
  error: playlistDetail([
    makeLink({
      sync_status: "error",
      last_sync_error: "Spotify returned 502 while fetching the playlist.",
    }),
  ]),
  unmatched: playlistDetail([
    makeLink({
      ...SYNCED,
      last_sync_tracks_added: 12,
      last_sync_tracks_removed: 0,
      last_sync_tracks_unmatched: 3,
    }),
  ]),
  "pull-only": playlistDetail([
    makeLink({ ...SYNCED, connector_name: "apple", sync_direction: "pull" }),
  ]),
  multiple: playlistDetail([
    makeLink({ ...SYNCED, id: "lnk_a" }),
    makeLink({
      id: "lnk_b",
      connector_name: "lastfm",
      sync_direction: "push",
      sync_status: "error",
      last_sync_error: "Auth token expired.",
      connector_playlist_name: "Loved Tracks",
    }),
  ]),
} satisfies Record<string, ApiMocks>;

/** The sync dialog. `safety_flagged` alone selects the destructive view. */
export const syncDialogStates = {
  first: syncDialog(json(makePreview({ has_comparison_data: false })), {}),
  "non-destructive": syncDialog(
    json(
      makePreview({
        tracks_to_add: 6,
        tracks_to_remove: 2,
        tracks_unchanged: 40,
      }),
    ),
  ),
  destructive: syncDialog(
    json(
      makePreview({
        tracks_to_remove: 47,
        tracks_unchanged: 3,
        safety_flagged: true,
        safety_removals: 47,
        safety_total: 50,
        safety_remaining: 3,
        safety_message:
          "This removes most of the playlist — double-check before continuing.",
      }),
    ),
  ),
  noop: syncDialog(json(makePreview({ tracks_unchanged: 50 }))),
  "preview-loading": syncDialog(pending()),
  "preview-error": syncDialog(
    errorRes(400, "PREVIEW_FAILED", "Preview failed"),
  ),
} satisfies Record<string, ApiMocks>;
