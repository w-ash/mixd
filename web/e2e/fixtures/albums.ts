/** The Albums list, and one album's page in every state that an album can be in. */
import type { AlbumDetailSchema } from "../../src/api/generated/model/albumDetailSchema";
import type { AlbumSummarySchema } from "../../src/api/generated/model/albumSummarySchema";
import type { AlbumTrackSchema } from "../../src/api/generated/model/albumTrackSchema";
import type { BatchPreferenceResponse } from "../../src/api/generated/model/batchPreferenceResponse";
import type { LibraryTrackSchema } from "../../src/api/generated/model/libraryTrackSchema";
import { parseSortParam } from "../../src/hooks/sort-param";
import {
  makeAlbumDetail,
  makeAlbumSummary,
  makeLibraryTrack,
} from "../../src/test/factories";
import { ARTISTS } from "./artists";
import { daysAgo, fixtureId, hoursAgo } from "./atoms";
import { type ApiMocks, json, type MockRequest, paged } from "./route-mock";
import { albumIdOf, LIBRARY, OUTSIDE_LIBRARY } from "./tracks";

// ─── Covers ──────────────────────────────────────────────────────────────────

/** A sleeve that needs no network: two inks and a simple figure. */
const sleeve = (paper: string, ink: string, figure: string): string =>
  `data:image/svg+xml,${encodeURIComponent(
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" fill="${paper}"/><g fill="${ink}">${figure}</g></svg>`,
  )}`;

const TIDES = sleeve(
  "#12343b",
  "#e1b382",
  '<circle cx="50" cy="38" r="19"/><path d="M0 62h100v4H0zM0 71h100v3H0zM0 79h100v2H0zM0 86h100v1H0z"/>',
);
const WINDOWS = sleeve(
  "#c3423f",
  "#fde8c9",
  '<path d="M18 20h12v16H18zM44 20h12v16H44zM70 20h12v16H70zM18 46h12v16H18zM70 46h12v16H70zM44 72h12v16H44z"/>',
);
const GRID = sleeve(
  "#efe9dc",
  "#22223b",
  '<path d="M0 100 100 0v14L14 100zM28 100 100 28v14L42 100zM56 100l44-44v14l-30 30z"/>',
);
const MOTH = sleeve(
  "#2b2d42",
  "#d9d3c7",
  '<path d="M50 30 12 12l10 44 28-8zM50 30l38-18-10 44-28-8zM48 28h4v44h-4z"/>',
);
/** An address that answers with no image. */
const BROKEN = "data:image/png;base64,AAAA";

// ─── List ────────────────────────────────────────────────────────────────────

const credit = (name: string) => ({
  name,
  artist_id: ARTISTS.find((artist) => artist.name === name)?.id ?? null,
});

const EVERYTHING =
  "Letters Home: The Complete Winter Sessions, Volumes One Through Four";

/** Every way a row can look. The titles are the ones that the library's tracks name. */
const ALBUMS: AlbumSummarySchema[] = (
  [
    [
      "Tidal Rooms",
      ["Mira Solene"],
      {
        album_type: "album",
        release_date: "2021-10-08T00:00:00Z",
        cover_url: TIDES,
        track_count: 9,
        play_count: 356,
        connectors: ["spotify", "lastfm", "musicbrainz"],
      },
    ],
    [
      EVERYTHING,
      [
        "The Northern Correspondence Ensemble",
        "Ada Quillfeather",
        "Tomasz Brzezinski-Lindqvist",
      ],
      {
        album_type: "album",
        secondary_types: ["compilation", "live"],
        release_date: "1997-01-01T00:00:00Z",
        cover_url: GRID,
        track_count: 48,
        play_count: 1204,
        connectors: ["spotify", "musicbrainz"],
      },
    ],
    // As the backfill leaves an album: a title, an artist, and its tracks.
    [
      "Low Water",
      ["Halden Fjord"],
      { track_count: 3, play_count: 74, connectors: [] },
    ],
    [
      "Night Bus",
      ["Paper Lanterns"],
      {
        album_type: "ep",
        release_date: "2019-05-17T00:00:00Z",
        cover_url: WINDOWS,
        track_count: 4,
        play_count: 155,
        connectors: ["spotify", "lastfm"],
      },
    ],
    [
      "Rust & Honey",
      ["Odessa Vane", "Cal Merrow"],
      {
        album_type: "single",
        release_date: "2024-02-02T00:00:00Z",
        cover_url: BROKEN,
        track_count: 1,
        play_count: 3,
      },
    ],
    [
      "Afterimage",
      ["Velour Arcade"],
      { track_count: 2, play_count: 105, connectors: ["spotify", "lastfm"] },
    ],
    ["Copper Wire", ["Static Orchard"], { track_count: 2, connectors: [] }],
    [
      "Mothlight",
      ["Mira Solene", "Halden Fjord"],
      {
        album_type: "single",
        release_date: "2022-11-25T00:00:00Z",
        cover_url: MOTH,
        track_count: 1,
        play_count: 96,
        connectors: ["spotify", "lastfm", "musicbrainz"],
      },
    ],
    [
      "Harbour Lights: Twenty Years of Tin Roof Records",
      [],
      {
        is_various: true,
        album_type: "album",
        secondary_types: ["compilation"],
        release_date: "2014-01-01T00:00:00Z",
        track_count: 31,
        play_count: 53,
        connectors: ["spotify", "musicbrainz"],
      },
    ],
    ["Untitled", ["Wren Okafor"], { track_count: 1 }],
    [
      "After Hours",
      ["Dial Tone Romance"],
      {
        album_type: "album",
        secondary_types: ["dj-mix"],
        release_date: "2016-08-01T00:00:00Z",
        cover_url: TIDES,
        track_count: 14,
        play_count: 1,
        connectors: ["spotify", "tidal"],
      },
    ],
  ] satisfies [string, string[], Partial<AlbumSummarySchema>][]
).map(([title, artists, rest]) =>
  makeAlbumSummary({
    id: albumIdOf(title),
    title,
    artists: artists.map(credit),
    ...rest,
  }),
);

/** More than one page, for the page controls. */
const MANY_ALBUMS = Array.from({ length: 128 }, (_, i) => ({
  ...ALBUMS[i % ALBUMS.length],
  id: fixtureId("album", i + 100),
}));

/** More albums by one artist than their page shows. */
const DISCOGRAPHY = [
  "Tidal Rooms",
  "Mothlight",
  "Everything the Tide Took Away, and Everything It Gave Back Again",
  "First Light",
  "Second Light",
  "Harbour Songs",
  "The Quiet Half",
  "Demos",
].map((title, i) =>
  makeAlbumSummary({
    id: albumIdOf(title),
    title,
    artists: [credit("Mira Solene")],
    release_date: i < 5 ? `${2024 - i}-01-01T00:00:00Z` : null,
    cover_url: [TIDES, MOTH, GRID, null, WINDOWS][i] ?? null,
    track_count: [9, 1, 14, 5, 6, 3, 2, 1][i],
  }),
);

const SORTABLE = {
  play_count: "Plays",
  title: "Title",
  release_date: "Released",
  track_count: "Tracks",
};

/** `GET /albums`, which searches, filters and sorts before it pages. */
const listAlbums =
  (albums: readonly AlbumSummarySchema[]) => (request: MockRequest) => {
    const { query } = request;
    const search = query.get("search")?.toLowerCase() ?? "";
    const artistId = query.get("artist_id");
    const { field, dir } = parseSortParam<keyof typeof SORTABLE>(
      query.get("sort"),
      SORTABLE,
      {
        field: "play_count",
        dir: "desc",
      },
    );
    const found = albums.filter(
      ({ title, artists }) =>
        [title, ...artists.map(({ name }) => name)].some((text) =>
          text.toLowerCase().includes(search),
        ) &&
        (!artistId || artists.some((a) => a.artist_id === artistId)),
    );
    const order = (a: AlbumSummarySchema, b: AlbumSummarySchema) =>
      field === "track_count" || field === "play_count"
        ? a[field] - b[field]
        : (a[field] ?? "").localeCompare(b[field] ?? "", "en");
    found.sort((a, b) => (dir === "asc" ? order(a, b) : order(b, a)));
    return paged(found)(request);
  };

// ─── Detail ──────────────────────────────────────────────────────────────────

type Place = [disc: number | null, number: number | null];

let trackCount = 0;
const albumTrack = (
  [disc_number, track_number]: Place,
  title: string,
  artist: string,
  seconds: number | null,
  rest: Partial<LibraryTrackSchema> = {},
): AlbumTrackSchema => {
  trackCount += 1;
  return {
    disc_number,
    track_number,
    track: makeLibraryTrack({
      id: fixtureId("track", 900 + trackCount),
      title,
      artists: [credit(artist)],
      duration_ms: seconds === null ? null : seconds * 1000,
      total_plays: 0,
      last_played: null,
      ...rest,
    }),
  };
};

const libraryTrack = (place: Place, title: string): AlbumTrackSchema => {
  const track = LIBRARY.find((known) => known.title === title);
  if (!track) throw new Error(`The library has no ${title}`);
  return { disc_number: place[0], track_number: place[1], track };
};

const mapping = (
  connector_name: string,
  title: string,
  rest: Partial<AlbumDetailSchema["connector_mappings"][number]> = {},
): AlbumDetailSchema["connector_mappings"][number] => ({
  connector_name,
  connector_album_identifier: `${connector_name}:${title}`,
  title,
  is_primary: true,
  match_method: "direct",
  confidence: 100,
  external_url: `https://example.com/${connector_name}`,
  ...rest,
});

const summaryOf = (title: string) =>
  ALBUMS.find((album) => album.title === title);

const MBID = "0c4b1e3a-0000-4000-8000-000000000009";

const TIDAL_ROOMS = makeAlbumDetail(
  [
    libraryTrack([1, 1], "Glass Harbour"),
    albumTrack([1, 2], "Undertow", "Mira Solene", 251, {
      connector_names: ["spotify", "lastfm"],
      preference: "yah",
      total_plays: 64,
      last_played: daysAgo(3),
    }),
    albumTrack([1, 3], "Low Rooms", "Mira Solene", 188, {
      total_plays: 12,
      last_played: daysAgo(40),
    }),
    libraryTrack([1, 5], "The Long Exhale"),
    albumTrack([1, 6], "Salt on the Stairs", "Mira Solene", 233, {
      is_liked: true,
      tags: ["mood:hypnotic"],
      total_plays: 31,
      last_played: daysAgo(8),
    }),
    albumTrack([1, 7], "Halogen", "Mira Solene", 205, {
      preference: "nah",
      total_plays: 2,
      last_played: daysAgo(500),
    }),
    albumTrack([1, 9], "A Room for the Weather", "Mira Solene", 342, {
      connector_names: ["spotify", "lastfm"],
      total_plays: 27,
      last_played: daysAgo(21),
    }),
    albumTrack([1, 10], "Ebb", "Mira Solene", 96, {
      total_plays: 19,
      last_played: daysAgo(21),
    }),
    albumTrack([1, 11], "Morning, Finally", "Mira Solene", 401, {
      is_liked: true,
      preference: "star",
      total_plays: 58,
      last_played: hoursAgo(50),
    }),
  ],
  {
    ...summaryOf("Tidal Rooms"),
    release_group_mbid: MBID,
    connector_mappings: [
      mapping("musicbrainz", "Tidal Rooms", { match_method: "mbid" }),
      mapping("spotify", "Tidal Rooms"),
      mapping("spotify", "Tidal Rooms (Deluxe Edition)", { is_primary: false }),
      mapping("lastfm", "Tidal Rooms", {
        match_method: "artist_title",
        external_url: null,
      }),
    ],
  },
);

const albumPage = (album: AlbumDetailSchema): ApiMocks => ({
  "GET /albums/{album_id}": json(album),
});

/** As the backfill leaves an album, and before any enrichment. */
const sparseAlbum = makeAlbumDetail(
  ["Kelp", "Room Tone", "Saltmarsh"].map((title) =>
    libraryTrack([null, null], title),
  ),
  summaryOf("Low Water"),
);

const longAlbum = makeAlbumDetail(
  [
    libraryTrack(
      [1, 1],
      "Everything We Carried Across the Frozen River (Live at the Old Grain Exchange, Extended Orchestral Version)",
    ),
    albumTrack(
      [1, 2],
      "Interlude",
      "The Northern Correspondence Ensemble & Ada Quillfeather",
      71,
    ),
  ],
  {
    ...summaryOf(EVERYTHING),
    track_count: 2,
    release_group_mbid: MBID,
    connector_mappings: [
      mapping(
        "spotify",
        `${EVERYTHING} (Remastered & Expanded Twenty-Fifth Anniversary Edition)`,
      ),
    ],
  },
);

const severalDiscs = makeAlbumDetail(
  [
    albumTrack([1, 1], "Tin Roof", "The Tin Swallows", 187, {
      total_plays: 8,
      last_played: daysAgo(30),
    }),
    albumTrack([1, 4], "Ferry Song", "Halden Fjord", 268, {
      preference: "star",
      total_plays: 40,
      last_played: daysAgo(2),
    }),
    albumTrack([1, 12], "Paper Boats", "Paper Lanterns", 214),
    albumTrack([2, 2], "Slipway", "Cal Merrow", 305, {
      tags: ["context:driving"],
      total_plays: 5,
      last_played: daysAgo(95),
    }),
    albumTrack([2, 3], "Lamplighter", "Odessa Vane", 242),
    albumTrack([null, null], "Hidden Track", "Wren Okafor", null),
  ],
  {
    ...summaryOf("Harbour Lights: Twenty Years of Tin Roof Records"),
    track_count: 6,
    release_group_mbid: MBID,
    connector_mappings: [
      mapping("spotify", "Harbour Lights: Twenty Years of Tin Roof Records"),
    ],
  },
);

const single = makeAlbumDetail([libraryTrack([1, 1], "Mothlight")], {
  ...summaryOf("Mothlight"),
  release_group_mbid: MBID,
  connector_mappings: [mapping("spotify", "Mothlight - Single")],
});

const outsideLibraryAlbum = makeAlbumDetail(
  OUTSIDE_LIBRARY.slice(0, 2).map((track, i) => ({
    disc_number: 1,
    track_number: i + 1,
    track,
  })),
  { ...summaryOf("Afterimage"), track_count: 0 },
);

export const albumMocks: ApiMocks = {
  "GET /albums": listAlbums(ALBUMS),
  ...albumPage(TIDAL_ROOMS),
};

export const manyAlbums: ApiMocks = { "GET /albums": listAlbums(MANY_ALBUMS) };
export const longDiscography: ApiMocks = {
  "GET /albums": listAlbums(DISCOGRAPHY),
};

/** The album page in every state but loading and error. */
export const albumStates = {
  sparse: albumPage(sparseAlbum),
  "long-names": albumPage(longAlbum),
  "several-discs": albumPage(severalDiscs),
  single: albumPage(single),
  "cover-broken": albumPage({ ...TIDAL_ROOMS, cover_url: BROKEN }),
  "outside-library": albumPage(outsideLibraryAlbum),
  "no-tracks": albumPage({
    ...makeAlbumDetail([], summaryOf("Afterimage")),
    track_count: 0,
  }),
} satisfies Record<string, ApiMocks>;

/** An album whose first track takes a new preference. One for each test. */
export const writableAlbum = (): ApiMocks => {
  let album = TIDAL_ROOMS;
  return {
    "GET /albums/{album_id}": () => json(album),
    "POST /tracks/preferences/batch": () => {
      const [first, ...rest] = TIDAL_ROOMS.tracks;
      album = {
        ...TIDAL_ROOMS,
        tracks: [
          { ...first, track: { ...first.track, preference: "yah" } },
          ...rest,
        ],
      };
      return json({
        changed: 1,
        tracks: [{ track_id: first.track.id, state: "yah", changed: true }],
      } satisfies BatchPreferenceResponse);
    },
  };
};
