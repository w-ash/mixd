import type { NowPlayingSchema } from "#/api/generated/model/nowPlayingSchema";
import type { PlayingItemSchema } from "#/api/generated/model/playingItemSchema";
import type { SteerResultSchema } from "#/api/generated/model/steerResultSchema";

/** What the API says when the service has nothing to play. */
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

/** A song that plays, 42 seconds in. */
export function nowPlaying({
  item,
  ...answer
}: Partial<Omit<NowPlayingSchema, "item">> & {
  item?: Partial<PlayingItemSchema>;
} = {}): NowPlayingSchema {
  return {
    ...NOTHING_PLAYS,
    state: "playing",
    progress_ms: 42_000,
    ...answer,
    item: {
      kind: "song",
      title: "Harbor Lights",
      artists: ["Marlow Quay", "Ines Vane"],
      image_url: null,
      duration_ms: 200_000,
      url: "https://open.spotify.com/track/song-a",
      song_id: "song-a",
      ...item,
    },
  };
}

/** The API's answer to an action that worked. */
export const DONE: SteerResultSchema = {
  outcome: "done",
  message: null,
  retry_after_seconds: null,
};
