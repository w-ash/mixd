/** The Playlists list, and the playlists a connector offers for import. */
import type {
  ConnectorLinkBriefSchema,
  ConnectorPlaylistBrowseResponse,
  PlaylistSummarySchema,
} from "../../src/api/generated/model";
import { parseSortParam } from "../../src/hooks/sort-param";
import {
  makeConnectorPlaylistBrowse,
  makePlaylistSummary,
} from "../../src/test/factories";
import { daysAgo, fixtureId, hoursAgo } from "./atoms";
import { type ApiMocks, json, type Mock, paged } from "./route-mock";

const link = (
  connector_name: string,
  sync_status: string,
  sync_direction = "pull",
): ConnectorLinkBriefSchema => ({
  connector_name,
  sync_direction,
  sync_status,
});

export const PLAYLISTS: PlaylistSummarySchema[] = (
  [
    [
      "Late Night Drive",
      "Slow rotation for the long road home.",
      128,
      [link("spotify", "synced")],
    ],
    [
      "Friday Kitchen",
      "Cook, pour, dance.",
      64,
      [link("spotify", "synced", "push"), link("lastfm", "error", "push")],
    ],
    [
      "Songs to Play While Watching the City Lights Blur Past at 2 A.M. After the Last Train Has Already Gone — Vol. III",
      "An overlong description that keeps going well past the width of any table cell, to show how the row clips or wraps it.",
      1042,
      [link("spotify", "syncing")],
    ],
    [
      "Ambient Staples",
      null,
      212,
      [link("apple", "synced"), link("spotify", "never_synced")],
    ],
    [
      "Starred, Not Played in a Year",
      "Built weekly by a workflow.",
      50,
      [link("spotify", "synced", "push")],
    ],
    ["Morning Pages", null, 37, []],
    [
      "Rainy Commute",
      "Headphones on, hood up.",
      81,
      [link("spotify", "never_synced")],
    ],
    ["Deep Focus", "Nothing with words.", 300, [link("spotify", "error")]],
    ["Coastal Road, Windows Down", null, 45, [link("tidal", "synced")]],
    ["Dinner for Six", "Warm, unhurried, no surprises.", 92, []],
    ["First Listen", null, 18, [link("spotify", "syncing")]],
    [
      "Gym — No Skips",
      "Everything above 125 BPM.",
      74,
      [link("spotify", "synced"), link("apple", "never_synced")],
    ],
    ["Wedding Shortlist", null, 156, []],
    [
      "B-Sides & Demos",
      "Rough edges welcome.",
      23,
      [link("lastfm", "synced", "push")],
    ],
    ["Empty for Now", null, 0, []],
  ] satisfies [string, string | null, number, ConnectorLinkBriefSchema[]][]
).map(([name, description, track_count, connector_links], i) =>
  makePlaylistSummary({
    id: fixtureId("playlist", i + 1),
    name,
    description,
    track_count,
    connector_links,
    updated_at: daysAgo(i * 11 + 1),
  }),
);

const SORTABLE = { name: "Name", track_count: "Tracks", updated_at: "Updated" };

/** `GET /playlists`, which searches and sorts before it pages. */
const listPlaylists: Mock = (request) => {
  const q = request.query.get("q")?.toLowerCase() ?? "";
  const { field, dir } = parseSortParam(request.query.get("sort"), SORTABLE, {
    field: "updated_at",
    dir: "desc",
  });
  const found = PLAYLISTS.filter(({ name }) => name.toLowerCase().includes(q));
  found.sort((a, b) =>
    String(a[field]).localeCompare(String(b[field]), "en", { numeric: true }),
  );
  if (dir === "desc") found.reverse();
  return paged(found)(request);
};

const IMPORTABLE: ConnectorPlaylistBrowseResponse = {
  data: PLAYLISTS.slice(0, 8).map(({ name, description, track_count }, i) =>
    makeConnectorPlaylistBrowse({
      connector_playlist_identifier: `sp${i + 1}`,
      name,
      description,
      track_count,
      import_status: i < 2 ? "imported" : "not_imported",
      open_url: i === 0 ? "https://open.example/playlist/1" : null,
      open_hint:
        i === 1 ? "Private, so it has no link. It is in your library." : null,
    }),
  ),
  from_cache: true,
  fetched_at: hoursAgo(2),
};

export const playlistMocks: ApiMocks = {
  "GET /playlists": listPlaylists,
  "GET /connectors/{service}/playlists": json(IMPORTABLE),
};

/** A cover that needs no network. */
export const COVER = `data:image/svg+xml,${encodeURIComponent(
  '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40"><rect width="40" height="40" fill="#7a4b2a"/><circle cx="20" cy="20" r="12" fill="#e0b04a"/></svg>',
)}`;

/** The import picker, where every second playlist has a cover. */
export const importWithArtwork: ApiMocks = {
  "GET /connectors/{service}/playlists": json({
    ...IMPORTABLE,
    data: IMPORTABLE.data.map((playlist, i) => ({
      ...playlist,
      image_url: i % 2 === 0 ? COVER : null,
    })),
  } satisfies ConnectorPlaylistBrowseResponse),
};

/** The import picker, where the first playlist tags its tracks. */
export const taggedImport: ApiMocks = {
  "GET /connectors/{service}/playlists": json({
    ...IMPORTABLE,
    data: IMPORTABLE.data.map((playlist, i) => ({
      ...playlist,
      current_assignments:
        i === 0
          ? [
              {
                assignment_id: fixtureId("assignment", 1),
                action_type: "add_tag",
                action_value: "context:drive",
              },
            ]
          : [],
    })),
  } satisfies ConnectorPlaylistBrowseResponse),
  "DELETE /playlist-assignments/{assignment_id}": json(null),
};

/** The import picker, where the last two playlists are not in the account. */
export const lostAccessImport: ApiMocks = {
  "GET /connectors/{service}/playlists": json({
    ...IMPORTABLE,
    data: [
      ...IMPORTABLE.data.slice(1, 4),
      makeConnectorPlaylistBrowse({
        connector_playlist_identifier: "37i9dQZF1DX4sWSpwq3LiO",
        name: "37i9dQZF1DX4sWSpwq3LiO",
        owner: null,
        track_count: 0,
        accessible: false,
        current_assignments: [
          {
            assignment_id: fixtureId("assignment", 1),
            action_type: "add_tag",
            action_value: "context:drive",
          },
        ],
      }),
      makeConnectorPlaylistBrowse({
        connector_playlist_identifier: "5FJXhjdILmRA2z5bvz4nzf",
        name: "5FJXhjdILmRA2z5bvz4nzf",
        owner: null,
        track_count: 0,
        accessible: false,
        import_status: "imported",
        current_assignments: [
          {
            assignment_id: fixtureId("assignment", 2),
            action_type: "set_preference",
            action_value: "star",
          },
        ],
      }),
    ],
  } satisfies ConnectorPlaylistBrowseResponse),
};
