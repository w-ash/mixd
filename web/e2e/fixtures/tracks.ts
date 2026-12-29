/**
 * The library: 25 invented tracks that cover every way a row can look, plus the
 * Track Detail and tag payloads derived from them.
 */
import type {
  ConnectorMappingSchema,
  LibraryTrackSchema,
  TagSummarySchema,
  TrackDetailSchema,
  TrackFacetsSchema,
  TrackSummarySchema,
} from "../../src/api/generated/model";
import type { BatchPreferenceResponse } from "../../src/api/generated/model/batchPreferenceResponse";
import { PREFERENCES } from "../../src/lib/preferences";
import { daysAgo, fixtureId, hoursAgo } from "./atoms";
import { TIDES } from "./covers";
import { PLAYLISTS } from "./playlists";
import { type ApiMocks, json, type MockRequest, paged } from "./route-mock";

type RowState = Partial<
  Pick<
    LibraryTrackSchema,
    "connector_names" | "preference" | "tags" | "total_plays" | "last_played"
  >
>;

const albumIds = new Map<string, string>();
/** One id for each album title, in the order that the rows name them. */
export const albumIdOf = (title: string): string => {
  const id = albumIds.get(title) ?? fixtureId("album", albumIds.size + 1);
  albumIds.set(title, id);
  return id;
};

let rowCount = 0;
function row(
  title: string,
  artists: string | string[],
  album: string | null,
  seconds: number | null,
  state: RowState = {},
): LibraryTrackSchema {
  rowCount += 1;
  return {
    id: fixtureId("track", rowCount),
    title,
    artists: [artists].flat().map((name) => ({ name })),
    album,
    album_id: album === null ? null : albumIdOf(album),
    duration_ms: seconds === null ? null : seconds * 1000,
    isrc: null,
    connector_names: ["spotify"],
    outside_library: false,
    preference: null,
    tags: [],
    total_plays: 0,
    last_played: null,
    ...state,
  };
}

const SPOTIFY_LASTFM = ["spotify", "lastfm"];

export const LIBRARY: LibraryTrackSchema[] = [
  row("Glass Harbour", "Mira Solene", "Tidal Rooms", 214, {
    connector_names: ["spotify", "lastfm", "apple", "musicbrainz"],
    preference: "star",
    tags: ["mood:hypnotic", "energy:low", "context:late night", "autumn"],
    total_plays: 143,
    last_played: hoursAgo(3),
  }),
  row(
    "Everything We Carried Across the Frozen River (Live at the Old Grain Exchange, Extended Orchestral Version)",
    [
      "The Northern Correspondence Ensemble",
      "Ada Quillfeather",
      "Tomasz Brzezinski-Lindqvist",
    ],
    "Letters Home: The Complete Winter Sessions, Volumes One Through Four",
    1127,
    {
      connector_names: SPOTIFY_LASTFM,
      preference: "yah",
      tags: ["mood:melancholy", "instrumental"],
      total_plays: 1204,
      last_played: hoursAgo(5),
    },
  ),
  row("Kelp", "Halden Fjord", "Low Water", 372, {
    connector_names: ["lastfm"],
    preference: "yah",
    total_plays: 47,
    last_played: daysAgo(2),
  }),
  row("Night Bus to Anywhere", "Paper Lanterns", "Night Bus", 198, {
    connector_names: SPOTIFY_LASTFM,
    preference: "star",
    tags: ["energy:high"],
    total_plays: 88,
    last_played: daysAgo(1),
  }),
  row("Rust & Honey", ["Odessa Vane", "Cal Merrow"], "Rust & Honey", 243, {
    preference: "hmm",
    total_plays: 3,
    last_played: daysAgo(41),
  }),
  row("Untitled Demo 4", "Wren Okafor", null, null),
  row("Sodium Lights", "Velour Arcade", "Afterimage", 226, {
    connector_names: SPOTIFY_LASTFM,
    tags: ["energy:high", "context:driving"],
    total_plays: 61,
    last_played: daysAgo(4),
  }),
  row("The Long Exhale", "Mira Solene", "Tidal Rooms", 407, {
    preference: "star",
    tags: ["mood:hypnotic", "energy:low"],
    total_plays: 72,
    last_played: daysAgo(6),
  }),
  row("Copper Wire", "Static Orchard", "Copper Wire", 181, {
    connector_names: ["apple"],
    preference: "nah",
    total_plays: 1,
    last_played: daysAgo(800),
  }),
  row("Every Window in the City", "Paper Lanterns", "Night Bus", 254, {
    connector_names: SPOTIFY_LASTFM,
    total_plays: 29,
    last_played: daysAgo(12),
  }),
  row("Saltmarsh", "Halden Fjord", "Low Water", 519, {
    connector_names: ["lastfm"],
    tags: ["mood:hypnotic"],
    total_plays: 18,
    last_played: daysAgo(35),
  }),
  row("Hold Music", "Dial Tone Romance", "Please Stay on the Line", 163, {
    preference: "hmm",
    tags: ["context:dinner"],
    total_plays: 7,
    last_played: daysAgo(63),
  }),
  row("Vermilion", "Juno Castellane", "Vermilion", 201, {
    connector_names: ["spotify", "tidal"],
    preference: "yah",
    total_plays: 54,
    last_played: daysAgo(9),
  }),
  row("Gravel", "Cal Merrow", "Two-Lane", 277, {
    total_plays: 12,
    last_played: daysAgo(120),
  }),
  row("Mothlight", ["Mira Solene", "Halden Fjord"], "Mothlight", 331, {
    connector_names: SPOTIFY_LASTFM,
    preference: "star",
    tags: ["mood:hypnotic", "context:late night"],
    total_plays: 96,
    last_played: hoursAgo(28),
  }),
  row("Parade Weather", "The Tin Swallows", "Parade Weather", 189, {
    preference: "nah",
    total_plays: 2,
    last_played: daysAgo(410),
  }),
  row("Second Sleep", "Odessa Vane", null, 296, {
    tags: ["energy:low"],
    total_plays: 21,
    last_played: daysAgo(17),
  }),
  row("Kilometre Zero", "Velour Arcade", "Afterimage", 238, {
    connector_names: SPOTIFY_LASTFM,
    preference: "yah",
    tags: ["energy:high", "context:driving"],
    total_plays: 44,
    last_played: daysAgo(7),
  }),
  row("Orchard Hymn", "Static Orchard", "Copper Wire", 312),
  row("Slow Dial", "Dial Tone Romance", "Please Stay on the Line", 205, {
    preference: "skip",
    total_plays: 5,
    last_played: daysAgo(95),
  }),
  row("Ivory Coastline", "Juno Castellane", "Vermilion", 222, {
    connector_names: ["spotify", "tidal"],
    total_plays: 33,
    last_played: daysAgo(14),
  }),
  row("Pine", "Wren Okafor", "Evergreens", 147, {
    preference: "hmm",
    total_plays: 4,
    last_played: daysAgo(200),
  }),
  row("Lanterns, Falling", "Paper Lanterns", "Night Bus", 266, {
    connector_names: SPOTIFY_LASTFM,
    tags: ["mood:melancholy"],
    total_plays: 38,
    last_played: daysAgo(22),
  }),
  row("Room Tone", "Halden Fjord", "Low Water", 604, {
    connector_names: ["lastfm"],
    total_plays: 9,
    last_played: daysAgo(150),
  }),
  row("Tomorrow's Paper", "The Tin Swallows", "Parade Weather", 175),
];

/** Songs that are not in the library. */
export const OUTSIDE_LIBRARY: LibraryTrackSchema[] = [
  row("Elevator to Nowhere", "Paper Lanterns", null, 187),
  row("Forty Winks (Radio Edit)", "Juno Castellane", null, 171),
  row("Interval Training", ["Cal Merrow", "Odessa Vane"], null, 354, {
    connector_names: SPOTIFY_LASTFM,
  }),
].map((track) => ({ ...track, outside_library: true }));

const count = (matches: (track: LibraryTrackSchema) => boolean): number =>
  LIBRARY.filter(matches).length;

const FACETS: TrackFacetsSchema = {
  preference: Object.fromEntries(
    PREFERENCES.map(({ value }) => [
      value,
      count((t) => t.preference === value),
    ]),
  ),
  connector: Object.fromEntries(
    ["spotify", "lastfm", "apple", "tidal"].map((name) => [
      name,
      count((t) => t.connector_names.includes(name)),
    ]),
  ),
};

// ─── Large lists ─────────────────────────────────────────────────────────────

/** Track `index` of an endless catalogue: the library, then numbered reprises. */
export function catalogTrack(index: number): TrackSummarySchema {
  const { title, artists, album, album_id, duration_ms } =
    LIBRARY[index % LIBRARY.length];
  const cycle = Math.floor(index / LIBRARY.length);
  return {
    id: fixtureId("track", index + 1),
    title: cycle === 0 ? title : `${title} (Reprise ${cycle})`,
    artists,
    album,
    album_id,
    duration_ms,
  };
}

// ─── Track detail ────────────────────────────────────────────────────────────

/** One service's record of the first library row. */
const record = (
  n: number,
  connector_name: string,
  overrides: Partial<ConnectorMappingSchema> = {},
): ConnectorMappingSchema => ({
  mapping_id: fixtureId("mapping", n),
  connector_name,
  connector_track_id: `${connector_name}-glass-harbour-${n}`,
  match_method: "direct",
  confidence: 100,
  origin: "automatic",
  is_primary: true,
  connector_track_title: LIBRARY[0].title,
  connector_track_artists: LIBRARY[0].artists.map(({ name }) => name),
  external_url: `https://example.test/${connector_name}/${n}`,
  ...overrides,
});

/** Track Detail for the first library row, matched surely on every service. */
export function makeTrackDetail(
  overrides: Partial<TrackDetailSchema> = {},
): TrackDetailSchema {
  const [track] = LIBRARY;
  return {
    id: track.id,
    title: track.title,
    artists: track.artists,
    album: track.album,
    album_id: track.album_id,
    cover_url: TIDES,
    duration_ms: track.duration_ms,
    release_date: "2021-10-08",
    isrc: "QZFXT2100417",
    connector_mappings: [
      record(1, "spotify"),
      record(2, "spotify", {
        match_method: "search_fallback",
        confidence: 91,
        is_primary: false,
        connector_track_title: `${track.title} - 2024 Remaster`,
      }),
      record(3, "apple"),
      record(4, "lastfm", {
        match_method: "artist_title",
        confidence: 62,
        origin: "manual_override",
        connector_track_title: "Glass Harbor",
        external_url: null,
      }),
      record(5, "musicbrainz", { match_method: "mbid" }),
    ],
    play_summary: {
      total_plays: track.total_plays ?? 0,
      first_played: daysAgo(1200),
      last_played: track.last_played,
    },
    playlists: [PLAYLISTS[0], PLAYLISTS[3]].map(
      ({ id, name, description }) => ({ id, name, description }),
    ),
    preference: track.preference,
    outside_library: false,
    tags: track.tags,
    ...overrides,
  };
}

export const trackPage = (overrides: Partial<TrackDetailSchema>): ApiMocks => ({
  "GET /tracks/{track_id}": json(makeTrackDetail(overrides)),
});

const NO_PLAYS = { total_plays: 0, first_played: null, last_played: null };
const LONG_ROW = LIBRARY[1];

/** The states of a track's page, by what is known of the track. */
export const trackStates = {
  "never-played": trackPage({
    play_summary: NO_PLAYS,
    playlists: [],
    tags: [],
    preference: null,
    connector_mappings: [record(1, "spotify")],
  }),
  "one-play": trackPage({
    play_summary: {
      total_plays: 1,
      first_played: daysAgo(3),
      last_played: daysAgo(3),
    },
    playlists: [],
    tags: [],
    preference: "hmm",
  }),
  "few-plays": trackPage({
    play_summary: {
      total_plays: 3,
      first_played: daysAgo(40),
      last_played: hoursAgo(3),
    },
  }),
  "doubtful-match": trackPage({
    connector_mappings: [
      record(1, "spotify"),
      record(3, "apple", {
        match_method: "search_fallback",
        confidence: 86,
        connector_track_title: "Glass Harbour (Live at Vega)",
      }),
    ],
  }),
  "doubtful-matches": trackPage({
    connector_mappings: [
      record(1, "spotify", { confidence: 64 }),
      record(3, "apple", {
        connector_track_title: "Glass Harbour (Live at Vega)",
      }),
      record(6, "tidal", { connector_track_title: "Glass Harbour - Demo" }),
    ],
  }),
  "outside-library": trackPage({
    ...OUTSIDE_LIBRARY[0],
    cover_url: null,
    release_date: null,
    isrc: null,
    connector_mappings: [],
    play_summary: NO_PLAYS,
    playlists: [],
  }),
  long: trackPage({
    title: LONG_ROW.title,
    artists: LONG_ROW.artists,
    album: LONG_ROW.album,
    album_id: LONG_ROW.album_id,
    duration_ms: LONG_ROW.duration_ms,
    preference: "skip",
    connector_mappings: [
      record(1, "spotify", { connector_track_title: LONG_ROW.title }),
      record(3, "apple", { connector_track_title: LONG_ROW.title }),
      record(6, "tidal", { connector_track_title: LONG_ROW.title }),
    ],
    tags: [
      ...["mood:hypnotic", "mood:melancholy", "energy:low", "autumn"],
      ...["context:late night", "context:dinner", "instrumental", "live"],
      ...["context:reading", "wedding shortlist", "strings"],
    ],
    playlists: Array.from({ length: 14 }, (_, i) => ({
      ...PLAYLISTS[i % PLAYLISTS.length],
      id: fixtureId("playlist", i + 1),
    })),
  }),
} satisfies Record<string, ApiMocks>;

// ─── Tags ────────────────────────────────────────────────────────────────────

const TAGS: TagSummarySchema[] = [
  ...new Set(LIBRARY.flatMap((track) => track.tags ?? [])),
].map((tag, i) => ({
  tag,
  namespace: tag.includes(":") ? tag.split(":")[0] : null,
  value: tag.split(":").at(-1) ?? tag,
  track_count: count((track) => track.tags?.includes(tag) ?? false),
  last_used_at: daysAgo(i * 9 + 1),
}));

/** The library after its first track is set to Yah. */
const RATED_LIBRARY = LIBRARY.map((track, i) =>
  i === 0 ? { ...track, preference: "yah" as const } : track,
);

/** `GET /tracks`, over a list that a write can change. */
const listTracks =
  (tracks: () => LibraryTrackSchema[], outside = OUTSIDE_LIBRARY) =>
  (request: MockRequest) => {
    const scope = request.query.get("library");
    const found = {
      in: tracks(),
      out: outside,
      all: [...outside, ...tracks()],
    }[scope === "out" || scope === "all" ? scope : "in"];
    return paged(found, {
      extra: (query) => ({
        facets: query.get("include_facets") === "true" ? FACETS : null,
      }),
    })(request);
  };

export const trackMocks: ApiMocks = {
  "GET /tracks": listTracks(() => LIBRARY),
  "GET /tracks/{track_id}": json(makeTrackDetail()),
  "GET /tags": json(TAGS),
};

/** A search that finds nothing but songs outside the library. */
export const outsideLibraryMatches: ApiMocks = {
  "GET /tracks": listTracks(() => [], OUTSIDE_LIBRARY.slice(0, 1)),
};

/** A library whose first track takes a new preference. One for each test. */
export const writableLibrary = (): ApiMocks => {
  let tracks = LIBRARY;
  return {
    "GET /tracks": listTracks(() => tracks),
    "POST /tracks/preferences/batch": () => {
      tracks = RATED_LIBRARY;
      return json({
        changed: 1,
        tracks: [{ track_id: LIBRARY[0].id, state: "yah", changed: true }],
      } satisfies BatchPreferenceResponse);
    },
  };
};
