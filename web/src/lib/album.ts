import type { AlbumSummarySchema } from "#/api/generated/model/albumSummarySchema";
import type { AlbumTrackSchema } from "#/api/generated/model/albumTrackSchema";
import { capitalize } from "#/lib/format";

/** The size of the cover in the header of an album's or a track's page. */
export const HERO_COVER_SIZE = "size-28 sm:size-48";

/** The types that a capital first letter does not name. */
const TYPE_LABELS: Record<string, string> = {
  ep: "EP",
  "dj-mix": "DJ mix",
};

const typeLabel = (type: string): string =>
  TYPE_LABELS[type] ?? capitalize(type);

/** The kind of release, such as "EP" or "Album, Live". Null until a service states it. */
export function albumTypeLabel({
  album_type,
  secondary_types,
}: Pick<AlbumSummarySchema, "album_type" | "secondary_types">): string | null {
  const types = [...(album_type ? [album_type] : []), ...secondary_types];
  return types.length > 0 ? types.map(typeLabel).join(", ") : null;
}

/** Where a track stands in its album's track list. */
export interface AlbumPlace {
  /** Null when no service states one. */
  number: number | null;
  /** The heading over the track, when it starts a group of a list that has several. */
  heading?: string;
}

/**
 * The place of each track by its id. `tracks` are in the API's order: by disc and
 * number, then the tracks with no number.
 */
export function albumPlaces(
  tracks: readonly AlbumTrackSchema[],
): ReadonlyMap<string, AlbumPlace> {
  const headings = tracks.map(({ disc_number, track_number }) =>
    // A service can leave the disc out when there is only one.
    track_number === null ? "Other tracks" : `Disc ${disc_number ?? 1}`,
  );
  const hasDiscs = tracks.some(({ disc_number }) => (disc_number ?? 1) > 1);
  return new Map(
    tracks.map(({ track, track_number }, i) => [
      track.id,
      {
        number: track_number,
        heading:
          hasDiscs && headings[i] !== headings[i - 1] ? headings[i] : undefined,
      },
    ]),
  );
}
