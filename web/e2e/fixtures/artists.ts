/** The Artists list and one artist's detail. Their tracks come from `/tracks`. */
import type {
  ArtistDetailSchema,
  ArtistSummarySchema,
} from "../../src/api/generated/model";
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

export const artistMocks: ApiMocks = {
  "GET /artists": paged(ARTISTS),
  "GET /artists/{artist_id}": json(ARTIST_DETAIL),
};
