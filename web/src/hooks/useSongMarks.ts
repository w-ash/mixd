import {
  queryOptions,
  useMutation,
  useMutationState,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import type { PreferenceState } from "#/api/generated/model";
import type { PlayingTrackSchema } from "#/api/generated/model/playingTrackSchema";
import {
  getGetPlayingTrackApiV1NowPlayingTrackGetQueryKey,
  getPlayingTrackApiV1NowPlayingTrackGet,
  markPlayingSongApiV1NowPlayingTrackPost,
} from "#/api/generated/now-playing/now-playing";
import { STALE } from "#/api/query-client";
import { useIsWindowFocused } from "#/hooks/useIsWindowFocused";
import {
  useOfferPreferenceUndo,
  useTrackPreference,
} from "#/hooks/useTrackPreference";
import { useTrackTags } from "#/hooks/useTrackTags";
import { normalizeTag, withoutTag, withTag } from "#/lib/tags";
import { toasts } from "#/lib/toasts";

/** A song as the service knows it. */
export interface PlayingSong {
  service: string;
  songId: string;
  title: string;
}

type Mark =
  | { kind: "preference"; state: PreferenceState | null }
  | { kind: "add"; tag: string }
  | { kind: "remove"; tag: string };

/** A mark, and the song that the user made it for. */
interface SongMark {
  song: PlayingSong;
  mark: Mark;
}

type Marks = Pick<PlayingTrackSchema, "preference" | "tags">;

const EARLY_MARKS = "early-song-marks";

const FAILED: Record<Mark["kind"], string> = {
  preference: "Failed to set preference",
  add: "Failed to add tag",
  remove: "Failed to remove tag",
};

const lookupParams = ({ service, songId }: PlayingSong) => ({
  service,
  song_id: songId,
});

/**
 * The lookup of the library's track. A user who comes back to the window after a
 * while sees what was marked elsewhere. It leaves out the abort signal: with it, a
 * mark that waits for the lookup is lost when the bar moves on.
 */
const lookupOf = (song: PlayingSong) =>
  queryOptions({
    queryKey: getGetPlayingTrackApiV1NowPlayingTrackGetQueryKey(
      lookupParams(song),
    ),
    queryFn: () => getPlayingTrackApiV1NowPlayingTrackGet(lookupParams(song)),
    staleTime: STALE.FAST,
  });

function withMark({ preference, tags }: Marks, mark: Mark): Marks {
  switch (mark.kind) {
    case "preference":
      return { preference: mark.state, tags };
    case "add":
      return { preference, tags: withTag(tags, mark.tag) };
    case "remove":
      return { preference, tags: withoutTag(tags, mark.tag) };
  }
}

/**
 * The preference and the tags of a song that plays, whether the library has it
 * or not.
 *
 * A mark made before the library's track is known waits in a queue. The first
 * one on a new song brings it into the library, and those behind it find it there.
 */
export function useSongMarks(song: PlayingSong) {
  const queryClient = useQueryClient();
  // This read wakes the database, so only a user who is here causes it.
  const isFocused = useIsWindowFocused();
  const { data } = useQuery({ ...lookupOf(song), enabled: isFocused });
  const track = data?.status === 200 ? data.data.track : null;

  const setPreference = useTrackPreference();
  const offerPreferenceUndo = useOfferPreferenceUndo();
  const { addTag, removeTag, offerUndoOfAdd } = useTrackTags();

  const markTrack = (track: PlayingTrackSchema, mark: Mark) => {
    if (mark.kind === "preference") setPreference([track], mark.state);
    else if (mark.kind === "add") addTag(track, mark.tag);
    else removeTag(track, mark.tag);
  };

  const { mutate: markEarly } = useMutation({
    mutationKey: [EARLY_MARKS],
    scope: { id: EARLY_MARKS },
    mutationFn: async ({ song, mark }: SongMark) => {
      // However old the answer is: the POST finds the track if there is one by now.
      const lookup = await queryClient.ensureQueryData(lookupOf(song));
      const known = lookup.status === 200 ? lookup.data.track : null;
      if (known) return { track: known, before: null };

      // A song that is not in the library has nothing to take off.
      if (
        mark.kind === "remove" ||
        (mark.kind === "preference" && !mark.state)
      ) {
        return null;
      }

      const saved = await markPlayingSongApiV1NowPlayingTrackPost({
        ...lookupParams(song),
        ...(mark.kind === "add"
          ? { tag: mark.tag }
          : { preference: mark.state }),
      });
      return saved.status === 200 ? saved.data : null;
    },
    onSuccess: (result, { song, mark }) => {
      if (!result) return;
      const { track, before } = result;
      if (!before) return markTrack(track, mark);

      queryClient.setQueryData(
        lookupOf(song).queryKey,
        (old) => old && { ...old, status: 200 as const, data: { track } },
      );
      // The song can have been marked elsewhere since the lookup.
      if (mark.kind === "preference") {
        if (before.preference === mark.state) return;
        offerPreferenceUndo([track], mark.state, [
          { track_id: track.id, state: before.preference },
        ]);
      } else {
        const tag = normalizeTag(mark.tag);
        if (!before.tags.includes(tag)) offerUndoOfAdd(track, tag);
      }
    },
    onError: (error, { mark }) => toasts.error(FAILED[mark.kind], error),
    meta: { suppressErrorToast: true, invalidates: ["tracks"] },
  });

  const waiting = useMutationState({
    filters: { mutationKey: [EARLY_MARKS], status: "pending" },
    select: ({ state }) => state.variables as SongMark,
  }).filter(
    (early) =>
      early.song.service === song.service && early.song.songId === song.songId,
  );
  const { preference, tags } = waiting.reduce<Marks>(
    (marks, { mark }) => withMark(marks, mark),
    { preference: track?.preference ?? null, tags: track?.tags ?? [] },
  );

  const make = (mark: Mark) =>
    track ? markTrack(track, mark) : markEarly({ song, mark });

  return {
    preference,
    tags,
    setPreference: (state: PreferenceState | null) =>
      make({ kind: "preference", state }),
    addTag: (tag: string) => make({ kind: "add", tag }),
    removeTag: (tag: string) => make({ kind: "remove", tag }),
  };
}
