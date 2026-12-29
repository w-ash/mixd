/** Which of a song's service records may be another song. */

import type {
  ConnectorMappingSchema,
  TrackDetailSchema,
} from "#/api/generated/model";

/** Why a match needs a look: the service's title, or a low confidence. */
export type MatchDoubt = "title" | "confidence";

const SURE_FROM = 80;

/** "- Remastered 2011", "(2011 Remaster)", "[Digitally Remastered Version]". */
const REMASTER = (() => {
  const words =
    "(?:\\d{4}\\s+)?(?:digital(?:ly)?\\s+)?remaster(?:ed)?(?:\\s+version)?(?:\\s+\\d{4})?";
  return new RegExp(`\\s*[([]${words}[)\\]]|\\s+-\\s+${words}$`, "gi");
})();

/** "(feat. Ada)", or "ft. Ada" up to a bracket, a spaced dash or the end. */
const GUESTS =
  /\s*[([](?:feat|ft|featuring)\b[^)\]]*[)\]]|\s+(?:feat|ft|featuring)\b(?:(?!\s-\s)[^([])*/gi;

/** The words of a title that tell one recording from another. */
function titleKey(title: string): string {
  const words = title
    .replace(GUESTS, "")
    .replace(REMASTER, "")
    .normalize("NFD")
    .replace(/\p{Mn}/gu, "")
    .replaceAll("&", " and ")
    .toLowerCase();
  // A title of symbols only is compared as it is.
  return words.replace(/[^\p{L}\p{N}]/gu, "") || title;
}

/**
 * Why this match is doubtful, or null. A match that the user made or accepted
 * never is: it keeps the confidence that it had before.
 */
export function matchDoubt(
  mapping: Pick<
    ConnectorMappingSchema,
    "confidence" | "connector_track_title" | "origin"
  >,
  trackTitle: string,
): MatchDoubt | null {
  if (mapping.origin === "manual_override") return null;
  const title = mapping.connector_track_title;
  if (title && titleKey(title) !== titleKey(trackTitle)) return "title";
  return mapping.confidence < SURE_FROM ? "confidence" : null;
}

/** The matches of a track that need a look, each with its reason. */
export function doubtfulMatches(
  track: Pick<TrackDetailSchema, "title" | "connector_mappings">,
) {
  return track.connector_mappings.flatMap((mapping) => {
    const doubt = matchDoubt(mapping, track.title);
    return doubt ? [{ mapping, doubt }] : [];
  });
}
