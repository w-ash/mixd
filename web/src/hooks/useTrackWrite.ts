import type { LibraryTrackSchema } from "#/api/generated/model";
import {
  getGetTrackDetailApiV1TracksTrackIdGetQueryKey,
  getListTracksApiV1TracksGetQueryKey,
} from "#/api/generated/tracks/tracks";
import { useOptimisticWrite } from "#/hooks/useOptimisticWrite";

/** Without params, the list key is the prefix of every cached page. */
const TRACK_COPIES = {
  listKey: getListTracksApiV1TracksGetQueryKey(),
  detailKey: getGetTrackDetailApiV1TracksTrackIdGetQueryKey,
};

/** The fields that a track has in lists and on its own page. */
type EditableTrack = Pick<LibraryTrackSchema, "id" | "preference" | "tags">;

/** Every optimistic write to tracks, in one queue. */
export const useTrackWrite = () =>
  useOptimisticWrite<EditableTrack>({
    queue: "tracks",
    copies: TRACK_COPIES,
    invalidates: ["tracks"],
  });
