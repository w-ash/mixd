/**
 * One optimistic favorite toggle for every surface that shows an artist heart.
 *
 * The heart flips in the cache before the request leaves and flips back if it
 * fails. Both the list pages and the detail page are rewritten on every toggle,
 * so a favorite made on one is already true on the other when it is reached —
 * whichever page owns the click.
 *
 * Nothing is invalidated here: the route-derived cache tags on the generated
 * mutations dirty the whole `artists` family, so the global
 * `MutationCache.onSuccess` refetches the truth for both queries.
 */

import { useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";

import {
  getGetArtistDetailApiV1ArtistsArtistIdGetQueryKey,
  getListArtistsApiV1ArtistsGetQueryKey,
  useFavoriteArtistApiV1ArtistsArtistIdFavoritePost,
  useUnfavoriteArtistApiV1ArtistsArtistIdFavoriteDelete,
} from "#/api/generated/artists/artists";
import type { ArtistSummarySchema } from "#/api/generated/model/artistSummarySchema";
import { patchCachedEntities } from "#/api/optimistic-patch";

/** Without params, the list key is the prefix of every cached page. */
const ARTIST_COPIES = {
  listKey: getListArtistsApiV1ArtistsGetQueryKey(),
  detailKey: getGetArtistDetailApiV1ArtistsArtistIdGetQueryKey,
};

export interface UseArtistFavoriteResult {
  /** Flip `artistId`, where `isFavorited` is the state it is flipping FROM. */
  toggle: (artistId: string, isFavorited: boolean) => void;
}

export function useArtistFavorite(): UseArtistFavoriteResult {
  const queryClient = useQueryClient();

  const showFavorite = (artistId: string, isFavorited: boolean) =>
    patchCachedEntities<ArtistSummarySchema>(
      queryClient,
      ARTIST_COPIES,
      new Map([[artistId, { is_favorited: isFavorited }]]),
    );

  const favorite = useFavoriteArtistApiV1ArtistsArtistIdFavoritePost({
    mutation: {
      meta: { errorLabel: "Failed to favorite artist" },
      onMutate: ({ artistId }) => showFavorite(artistId, true),
      onError: (_error, _variables, rollback) => rollback?.(),
    },
  });

  const unfavorite = useUnfavoriteArtistApiV1ArtistsArtistIdFavoriteDelete({
    mutation: {
      meta: { errorLabel: "Failed to remove favorite" },
      onMutate: ({ artistId }) => showFavorite(artistId, false),
      onError: (_error, _variables, rollback) => rollback?.(),
    },
  });

  const toggle = useCallback(
    (artistId: string, isFavorited: boolean) => {
      const mutation = isFavorited ? unfavorite : favorite;
      mutation.mutate({ artistId });
    },
    [favorite, unfavorite],
  );

  return { toggle };
}
