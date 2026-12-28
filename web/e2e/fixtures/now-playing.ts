/** What the user's streaming service plays. */
import type { NowPlayingSchema } from "../../src/api/generated/model/nowPlayingSchema";
import type { PlayingTrackLookupSchema } from "../../src/api/generated/model/playingTrackLookupSchema";
import type { SteerResultSchema } from "../../src/api/generated/model/steerResultSchema";
import { fixtureId } from "./atoms";
import { type ApiMocks, json } from "./route-mock";

export const NOTHING_PLAYS: NowPlayingSchema = {
  state: "nothing",
  service: "spotify",
  service_label: "Spotify",
  item: null,
  progress_ms: null,
  blocked_actions: [],
  message: null,
  retry_after_seconds: null,
};

/** A cover that needs no network. */
const COVER = `data:image/svg+xml,${encodeURIComponent(
  '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8"><rect width="8" height="8" fill="#7a3b2e"/><circle cx="4" cy="4" r="3" fill="#e3b565"/></svg>',
)}`;

const song: NowPlayingSchema = {
  ...NOTHING_PLAYS,
  state: "playing",
  progress_ms: 72_000,
  blocked_actions: ["previous"],
  item: {
    kind: "song",
    title: "The Long Way Down to the Harbor (Live at the Glasshouse)",
    artists: ["Marlow Quay", "Ines Vane"],
    image_url: COVER,
    duration_ms: 254_000,
    url: "https://open.spotify.com/track/harbor",
    song_id: "harbor",
  },
};

export const NOW_PLAYING = {
  song,
  podcast: {
    ...song,
    state: "paused",
    blocked_actions: [],
    item: {
      kind: "episode",
      title: "Who Pressed This? Part Two",
      artists: ["The Runout Groove"],
      image_url: null,
      duration_ms: 3_120_000,
      url: "https://open.spotify.com/episode/groove",
      song_id: null,
    },
  },
  scopeMissing: {
    ...NOTHING_PLAYS,
    state: "scope_missing",
    message:
      "Reconnect Spotify so that mixd can show and steer what plays there.",
  },
} satisfies Record<string, NowPlayingSchema>;

/** The endpoints of the bar, with a library track that has a mark of each kind. */
export const playingMocks = (
  playing: NowPlayingSchema = NOW_PLAYING.song,
): ApiMocks => ({
  "GET /now-playing": json(playing),
  "GET /now-playing/track": json({
    track: {
      id: fixtureId("track", 90),
      title: playing.item?.title ?? "",
      preference: "yah",
      tags: ["dusk", "mood:slow-burn", "sunday"],
    },
  } satisfies PlayingTrackLookupSchema),
  "POST /now-playing/{action}": json({
    outcome: "done",
    message: null,
    retry_after_seconds: null,
  } satisfies SteerResultSchema),
});
