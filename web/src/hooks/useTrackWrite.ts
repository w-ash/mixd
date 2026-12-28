import { getGetAlbumDetailApiV1AlbumsAlbumIdGetQueryKey } from "#/api/generated/albums/albums";
import type { LibraryTrackSchema } from "#/api/generated/model";
import { getGetPlayingTrackApiV1NowPlayingTrackGetQueryKey } from "#/api/generated/now-playing/now-playing";
import {
  getGetTrackDetailApiV1TracksTrackIdGetQueryKey,
  getListTracksApiV1TracksGetQueryKey,
} from "#/api/generated/tracks/tracks";
import type { CachedCopies } from "#/api/optimistic-patch";
import { useOptimisticWrite } from "#/hooks/useOptimisticWrite";

/** Where the path of every album page starts. */
const [ALBUM_PAGES] = getGetAlbumDetailApiV1AlbumsAlbumIdGetQueryKey("");

/** The track of the song that plays. */
const [PLAYING_TRACK] = getGetPlayingTrackApiV1NowPlayingTrackGetQueryKey();

/** Without params, the list key is the prefix of every cached page. */
const TRACK_COPIES: CachedCopies = {
  listKey: getListTracksApiV1TracksGetQueryKey(),
  detailKey: getGetTrackDetailApiV1TracksTrackIdGetQueryKey,
  isOtherPage: ([path]) =>
    String(path).startsWith(ALBUM_PAGES) || path === PLAYING_TRACK,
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
