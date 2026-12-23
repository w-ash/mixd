import type { AlbumSummarySchema } from "#/api/generated/model/albumSummarySchema";
import { ArtistCredits } from "#/components/shared/ArtistCredits";

interface AlbumArtistsProps {
  album: Pick<AlbumSummarySchema, "artists">;
}

/** An album's credits. Only a various-artists album has none. */
export function AlbumArtists({ album: { artists } }: AlbumArtistsProps) {
  return artists.length > 0 ? (
    <ArtistCredits artists={artists} />
  ) : (
    "Various Artists"
  );
}
