/** The Artists list and one artist's detail. Their tracks come from `/tracks`. */
import type {
  ArtistDetailSchema,
  ArtistSummarySchema,
} from "../../src/api/generated/model";
import type { ComparedArtistSchema } from "../../src/api/generated/model/comparedArtistSchema";
import type { ReplacedAnswersSchema } from "../../src/api/generated/model/replacedAnswersSchema";
import { makeArtistSummary } from "../../src/test/factories";
import { fixtureId } from "./atoms";
import { type ApiMocks, json, paged } from "./route-mock";

export const ARTISTS: ArtistSummarySchema[] = (
  [
    [
      "Mira Solene",
      { kind: "person", is_favorited: true, track_count: 41, play_count: 1874 },
    ],
    [
      "The Northern Correspondence Ensemble & Ada Quillfeather",
      {
        kind: "group",
        track_count: 212,
        play_count: 1203,
        connectors: ["spotify", "lastfm", "musicbrainz"],
      },
    ],
    [
      "Halden Fjord",
      {
        kind: "group",
        is_favorited: true,
        track_count: 28,
        play_count: 640,
        connectors: ["lastfm"],
      },
    ],
    [
      "Paper Lanterns",
      {
        kind: "group",
        is_favorited: true,
        track_count: 33,
        play_count: 412,
        connectors: ["spotify", "lastfm"],
      },
    ],
    ["Odessa Vane", { kind: "person", track_count: 9, play_count: 96 }],
    ["Cal Merrow", { kind: "person", track_count: 6, play_count: 71 }],
    [
      "Velour Arcade",
      {
        kind: "group",
        track_count: 17,
        play_count: 58,
        connectors: ["spotify", "lastfm"],
      },
    ],
    [
      "Static Orchard",
      { track_count: 4, play_count: 33, connectors: ["apple_music"] },
    ],
    ["Dial Tone Romance", { track_count: 5, play_count: 20 }],
    [
      "Juno Castellane",
      {
        kind: "person",
        track_count: 12,
        play_count: 14,
        connectors: ["spotify", "tidal"],
      },
    ],
    ["The Tin Swallows", { kind: "other", track_count: 2, play_count: 3 }],
    ["Wren Okafor", { track_count: 1, connectors: [] }],
  ] satisfies [string, Partial<ArtistSummarySchema>][]
).map(([name, overrides], i) =>
  makeArtistSummary({ id: fixtureId("artist", i + 1), name, ...overrides }),
);

export const ARTIST_DETAIL: ArtistDetailSchema = {
  ...ARTISTS[0],
  mbid: "5f0c1b7a-0000-4000-8000-000000000001",
  details_pending: false,
  connector_mappings: [
    {
      connector_name: "spotify",
      connector_artist_identifier: "4FxMiraSolene000000001",
      name: "Mira Solene",
      is_primary: true,
      match_method: "direct",
      confidence: 100,
    },
    {
      connector_name: "lastfm",
      connector_artist_identifier: "Mira Solene",
      name: "Mira Solène",
      match_method: "artist_title",
      confidence: 86,
    },
  ],
  related: [
    {
      name: "Solene & Fjord",
      relation: "member of",
      connector_name: "musicbrainz",
    },
  ],
};

// ─── Artists that share a name ───────────────────────────────────────────────

const namesake = (
  n: number,
  overrides: Partial<ComparedArtistSchema> = {},
): ComparedArtistSchema => ({
  id: fixtureId("artist", 100 + n),
  name: "Meridian",
  disambiguation: null,
  track_count: 1,
  play_count: 0,
  example_title: "Slow Tide",
  decided_by: null,
  ...overrides,
});

const MERIDIAN: ArtistDetailSchema = {
  ...ARTIST_DETAIL,
  name: "Meridian",
  kind: "group",
  is_favorited: false,
  same_name: { disambiguation: "ambient duo from Bergen", example_title: null },
  connector_mappings: ARTIST_DETAIL.connector_mappings
    ?.slice(0, 1)
    .map((mapping) => ({ ...mapping, name: "Meridian" })),
  related: [],
};

const JAZZ_TRIO = namesake(1, {
  disambiguation: "jazz trio from Leeds",
  track_count: 6,
  example_title: "Harbour Lights",
  decided_by: "musicbrainz",
});

const STRAY_RELEASE = namesake(2);

/** What one artist's page says about the others with its name, by state. */
export const namesakeStates = {
  "same-name-one": { others: [STRAY_RELEASE] },
  "same-name-four": {
    others: [
      JAZZ_TRIO,
      namesake(3, { track_count: 2, example_title: "Night Ferry" }),
      STRAY_RELEASE,
      namesake(4, { example_title: "Paper Moon (Extended Mix)" }),
    ],
  },
  "same-name-told-apart": {
    others: [
      JAZZ_TRIO,
      namesake(3, { track_count: 0, example_title: null, decided_by: "user" }),
    ],
  },
  "parted-other-name": {
    same_name: null,
    others: [namesake(7, { name: "Meridian (NO)", decided_by: "user" })],
  },
  "same-name-long": {
    name: "The Northern Correspondence Ensemble & Ada Quillfeather",
    same_name: { disambiguation: null, example_title: "Kelp" },
    others: [
      namesake(5, {
        name: "The Northern Correspondence Ensemble & Ada Quillfeather",
        track_count: 1204,
        example_title:
          "Everything We Carried Across the Frozen River Before the Thaw, Pts. I–IV (Live at the Assembly Rooms)",
        disambiguation:
          "chamber collective from Tromsø that records with visiting singers, not the 1970s choir of the same name",
      }),
    ],
  },
  "includes-one": {
    same_name: null,
    includes: [namesake(6, { decided_by: "musicbrainz" })],
  },
  "includes-two-and-others": {
    includes: [
      namesake(6, {
        track_count: 4,
        example_title: "Low Sun",
        decided_by: "musicbrainz",
      }),
      namesake(7, { name: "Meridian (NO)", decided_by: "user" }),
    ],
    others: [JAZZ_TRIO, STRAY_RELEASE],
  },
} satisfies Record<string, Partial<ArtistDetailSchema>>;

/** The page of one of those states. An answer moves an artist, as in the API. */
export const namesakePage =
  (state: keyof typeof namesakeStates) => (): ApiMocks => {
    let shown: ArtistDetailSchema = { ...MERIDIAN, ...namesakeStates[state] };
    return {
      "GET /artists/{artist_id}": () => json(shown),
      "PUT /artists/{artist_id}/answers/{other_id}": ({ params, body }) => {
        const { same } = body as { same: boolean };
        const { includes = [], others = [] } = shown;
        const bySongs = (a: ComparedArtistSchema, b: ComparedArtistSchema) =>
          b.track_count - a.track_count || a.id.localeCompare(b.id);
        const isIt = ({ id }: ComparedArtistSchema) => id === params.other_id;
        const answered = [...includes, ...others]
          .filter(isIt)
          .map((artist) => ({ ...artist, decided_by: "user" as const }));
        shown = {
          ...shown,
          includes: [
            ...includes.filter((artist) => !isIt(artist)),
            ...(same ? answered : []),
          ].sort(bySongs),
          others: [
            ...others.filter((artist) => !isIt(artist)),
            ...(same ? [] : answered),
          ].sort(bySongs),
        };
        return json({ replaced: [] } satisfies ReplacedAnswersSchema);
      },
    };
  };

const sameNameRow = (
  n: number,
  name: string,
  sameName: ArtistSummarySchema["same_name"],
  counts: Partial<ArtistSummarySchema>,
) =>
  makeArtistSummary({
    id: fixtureId("artist", 200 + n),
    name,
    same_name: sameName,
    ...counts,
  });

/** The list in the "same name" scope, and a name that MusicBrainz tells apart. */
export const SAME_NAME_ARTISTS: ArtistSummarySchema[] = [
  sameNameRow(
    1,
    "Halden Fjord",
    { disambiguation: null, example_title: "Kelp" },
    { track_count: 28, play_count: 640, is_favorited: true },
  ),
  sameNameRow(
    2,
    "Halden Fjord",
    { disambiguation: null, example_title: "Saltmarsh (Dub)" },
    { track_count: 1, play_count: 2 },
  ),
  sameNameRow(
    3,
    "Meridian",
    { disambiguation: "ambient duo from Bergen", example_title: "Low Sun" },
    { kind: "group", track_count: 41, play_count: 1874 },
  ),
  sameNameRow(
    4,
    "Meridian",
    { disambiguation: "jazz trio from Leeds", example_title: "Harbour Lights" },
    { kind: "group", track_count: 6, play_count: 71 },
  ),
  sameNameRow(
    5,
    "Meridian",
    { disambiguation: null, example_title: "Slow Tide" },
    { track_count: 1 },
  ),
  sameNameRow(
    6,
    "The Northern Correspondence Ensemble & Ada Quillfeather",
    {
      disambiguation:
        "chamber collective from Tromsø that records with visiting singers, not the 1970s choir",
      example_title: null,
    },
    { kind: "group", track_count: 212, play_count: 1203 },
  ),
  sameNameRow(
    7,
    "The Northern Correspondence Ensemble & Ada Quillfeather",
    {
      disambiguation: null,
      example_title:
        "Everything We Carried Across the Frozen River Before the Thaw, Pts. I–IV",
    },
    { track_count: 1, play_count: 1, connectors: ["spotify", "lastfm"] },
  ),
];

export const artistMocks: ApiMocks = {
  "GET /artists": paged(ARTISTS),
  "GET /artists/{artist_id}": json(ARTIST_DETAIL),
};
