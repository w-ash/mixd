/** The clock and the ids that every fixture shares. */

/** "Now" in every spec, so relative dates render the same on every run. */
export const FIXED_NOW = new Date("2026-08-20T12:00:00Z");

export const hoursAgo = (hours: number): string =>
  new Date(FIXED_NOW.getTime() - hours * 3_600_000).toISOString();

export const daysAgo = (days: number): string => hoursAgo(days * 24);

const ID_GROUPS = {
  track: "0001",
  playlist: "0002",
  entry: "0003",
  artist: "0004",
  workflow: "0005",
  run: "0006",
  operation: "0007",
  schedule: "0008",
  play: "0009",
  mapping: "000a",
  assignment: "000b",
  album: "000c",
} as const;

/** A stable UUIDv7-shaped id: the group says what it names, `n` says which. */
export const fixtureId = (group: keyof typeof ID_GROUPS, n: number): string =>
  `019d${ID_GROUPS[group]}-0000-7000-8000-${String(n).padStart(12, "0")}`;
