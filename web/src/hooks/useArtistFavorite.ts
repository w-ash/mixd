import { useCallback } from "react";

import {
  favoriteArtistApiV1ArtistsArtistIdFavoritePost,
  getGetArtistDetailApiV1ArtistsArtistIdGetQueryKey,
  getListArtistsApiV1ArtistsGetQueryKey,
  unfavoriteArtistApiV1ArtistsArtistIdFavoriteDelete,
} from "#/api/generated/artists/artists";
import type { ArtistSummarySchema } from "#/api/generated/model/artistSummarySchema";
import { useOptimisticWrite } from "#/hooks/useOptimisticWrite";

/** Without params, the list key is the prefix of every cached page. */
const ARTIST_COPIES = {
  listKey: getListArtistsApiV1ArtistsGetQueryKey(),
  detailKey: getGetArtistDetailApiV1ArtistsArtistIdGetQueryKey,
};

export interface UseArtistFavoriteResult {
  /** Flip `artistId`, where `isFavorited` is the state it is flipping FROM. */
  toggle: (artistId: string, isFavorited: boolean) => void;
}

/**
 * One favorite toggle for every surface that shows an artist heart. The list and
 * the artist's own page change together, whichever one owns the click.
 */
export function useArtistFavorite(): UseArtistFavoriteResult {
  const write = useOptimisticWrite<ArtistSummarySchema>({
    queue: "artists",
    copies: ARTIST_COPIES,
    invalidates: ["artists"],
  });

  const toggle = useCallback(
    (artistId: string, isFavorited: boolean) => {
      const send: (id: string) => Promise<unknown> = isFavorited
        ? unfavoriteArtistApiV1ArtistsArtistIdFavoriteDelete
        : favoriteArtistApiV1ArtistsArtistIdFavoritePost;
      void write({
        changes: new Map([[artistId, () => ({ is_favorited: !isFavorited })]]),
        send: () => send(artistId),
        errorLabel: isFavorited
          ? "Failed to remove favorite"
          : "Failed to favorite artist",
      });
    },
    [write],
  );

  return { toggle };
}
