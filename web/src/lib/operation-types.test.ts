import { describe, expect, it } from "vitest";

import {
  isOperationGroup,
  OPERATION_TYPES,
  operationLabel,
} from "./operation-types";

describe("operationLabel", () => {
  it("returns the display label for a known operation type", () => {
    expect(operationLabel("import_lastfm_history")).toBe(
      "Last.fm history import",
    );
  });

  it("labels playlist import connector-generically", () => {
    expect(operationLabel("import_connector_playlists")).toBe(
      "Playlist import",
    );
  });

  it("labels a scheduled sync by the work it does", () => {
    expect(operationLabel("sync:lastfm:plays")).toBe("Last.fm history import");
    expect(operationLabel("sync:tidal:plays")).toBe("Operation");
    expect(operationLabel("resync:lastfm:plays")).toBe("Operation");
  });

  it("falls back to a generic phrase for a type this build does not know", () => {
    expect(operationLabel("import_tidal_likes")).toBe("Operation");
  });

  it("does not treat inherited object keys as operation types", () => {
    expect(operationLabel("constructor")).toBe("Operation");
  });
});

describe("isOperationGroup", () => {
  it.each([
    ["enrichment", true],
    ["imports", false],
    ["constructor", false],
    [null, false],
  ])("reads %s from the URL as a filter: %s", (value, expected) => {
    expect(isOperationGroup(value)).toBe(expected);
  });
});

describe("OPERATION_TYPES", () => {
  it("gives every type a label and at least one count key", () => {
    for (const [type, spec] of Object.entries(OPERATION_TYPES)) {
      expect(spec.label, type).not.toBe("");
      expect(spec.countKeys.length, type).toBeGreaterThan(0);
    }
  });

  it("pluralizes titles and falls back to a zero-count phrase", () => {
    const spec = OPERATION_TYPES.import_lastfm_history;
    expect(spec.title(1)).toBe("Imported 1 scrobble");
    expect(spec.title(2)).toBe("Imported 2 scrobbles");
    expect(spec.title(0)).toBe("Import complete");
  });

  it.each(["import_spotify_recent", "import_apple_recent"] as const)(
    "%s gives the count of recent plays once",
    (type) => {
      expect(OPERATION_TYPES[type].title(1)).toBe("Imported 1 recent play");
      expect(OPERATION_TYPES[type].title(3)).toBe("Imported 3 recent plays");
    },
  );

  it("says how many artists an enrichment run identified", () => {
    const { countKeys, title } = OPERATION_TYPES.artist_enrichment;
    expect(countKeys[0]).toBe("resolved");
    expect(title(1)).toBe("Identified 1 artist");
    expect(title(12)).toBe("Identified 12 artists");
    expect(title(0)).toBe("Enrichment complete");
  });

  it.each([
    ["sync_playlist_link", 0, "Playlist synced"],
    ["sync_playlist_link", 1, "Playlist synced, 1 track added"],
    ["sync_playlist_link", 4, "Playlist synced, 4 tracks added"],
    ["rebuild_play_history", 0, "Rebuild complete"],
    ["rebuild_play_history", 1, "Rebuilt 1 play"],
    ["rebuild_play_history", 9, "Rebuilt 9 plays"],
  ] as const)("titles %s with %i as %s", (type, count, title) => {
    expect(OPERATION_TYPES[type].title(count)).toBe(title);
  });
});
