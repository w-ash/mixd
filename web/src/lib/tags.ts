/**
 * Spell a tag as the server's `normalize_tag` does. The server also refuses some
 * tags, and has the last word.
 */
export const normalizeTag = (raw: string): string =>
  raw.trim().toLowerCase().replace(/\s+/g, " ");

/** The tags with one more, unless it is there already. */
export const withTag = (tags: readonly string[], raw: string): string[] => [
  ...new Set([...tags, normalizeTag(raw)]),
];

export const withoutTag = (tags: readonly string[], tag: string): string[] =>
  tags.filter((other) => other !== tag);
