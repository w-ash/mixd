/** Play history: the feed at `/library/plays` and Track Detail's section. */
import type {
  PlayEventSchema,
  PlayHistogramResponse,
  PlayListResponse,
} from "../../src/api/generated/model";
import { formatArtists } from "../../src/lib/format";
import { daysAgo, fixtureId, hoursAgo } from "./atoms";
import { type ApiMocks, json, type Mock } from "./route-mock";
import { LIBRARY } from "./tracks";

let playCount = 0;
function play(
  trackIndex: number,
  played_at: string,
  source_services = ["spotify"],
): PlayEventSchema {
  playCount += 1;
  const track = LIBRARY[trackIndex];
  return {
    id: fixtureId("play", playCount),
    track_id: track.id,
    title: track.title,
    artists: formatArtists(track.artists),
    played_at,
    ms_played: source_services.includes("spotify")
      ? (track.duration_ms ?? null)
      : null,
    service: source_services[0],
    source_services,
  };
}

/** Several days: one run that collapses to ×3, merged sources, a long title. */
const FEED: PlayEventSchema[] = [
  play(0, hoursAgo(2)),
  play(0, hoursAgo(2.2)),
  play(0, hoursAgo(2.4)),
  play(1, hoursAgo(5), ["spotify", "lastfm"]),
  play(2, hoursAgo(9), ["lastfm"]),
  play(3, hoursAgo(26)),
  play(14, hoursAgo(28), ["spotify", "lastfm"]),
  play(2, hoursAgo(32), ["lastfm"]),
  play(6, daysAgo(4)),
  play(7, daysAgo(6)),
  play(17, daysAgo(7), ["spotify", "lastfm"]),
  play(12, daysAgo(9)),
  play(0, daysAgo(10)),
  play(0, daysAgo(12), ["spotify", "lastfm"]),
  play(0, daysAgo(16)),
];

const WEEKLY_PLAYS = [4, 9, 2, 0, 7, 14, 6, 3, 11, 5, 8, 10];
const HISTOGRAM: PlayHistogramResponse = {
  bucket: "week",
  bins: WEEKLY_PLAYS.map((count, i) => ({
    bucket_start: daysAgo((WEEKLY_PLAYS.length - 1 - i) * 7 + 3),
    count,
  })),
};

/** One song over three years, with the months in which it was not played. */
const MONTHLY_PLAYS = [
  ...[2, 9, 14, 11, 6, 4, 3, 0, 1, 5, 7, 4, 2, 2, 0, 0, 0, 1, 0, 3],
  ...[8, 6, 4, 2, 1, 0, 0, 0, 0, 2, 3, 1, 0, 5, 9, 7, 4, 6, 3, 8],
];
const TRACK_HISTOGRAM: PlayHistogramResponse = {
  bucket: "month",
  bins: MONTHLY_PLAYS.map((count, i) => ({
    bucket_start: new Date(Date.UTC(2023, 4 + i)).toISOString(),
    count,
  })),
};

/** `track_id` narrows the feed, as Track Detail asks for one track's plays. */
const feed: Mock = ({ query }) => {
  const trackId = query.get("track_id");
  return json({
    data: FEED.filter((event) => !trackId || event.track_id === trackId),
    limit: Number(query.get("limit") ?? 50),
    next_cursor: null,
  } satisfies PlayListResponse);
};

export const playMocks: ApiMocks = {
  "GET /plays": feed,
  "GET /plays/histogram": ({ query }) =>
    json(query.has("track_id") ? TRACK_HISTOGRAM : HISTOGRAM),
};

export const emptyPlays: ApiMocks = {
  "GET /plays": json({
    data: [],
    limit: 50,
    next_cursor: null,
  } satisfies PlayListResponse),
  "GET /plays/histogram": json({
    bucket: "month",
    bins: [],
  } satisfies PlayHistogramResponse),
};
