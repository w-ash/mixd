import { describe, expect, it } from "vitest";

import {
  isOperationGroup,
  OPERATION_TYPES,
  operationLabel,
  operationSpec,
} from "./operation-types";

describe("operationLabel", () => {
  it("returns the display label for a known operation type", () => {
    expect(operationLabel("rebuild_play_history")).toBe("Play history rebuild");
  });

  it("labels playlist import connector-generically", () => {
    expect(operationLabel("import_connector_playlists")).toBe(
      "Playlist import",
    );
  });

  it.each([
    ["sync:lastfm:plays", "Last.fm plays"],
    ["sync:spotify:likes", "Spotify likes"],
    ["sync:lastfm:likes_export", "Likes to Last.fm"],
    // A service whose sync is newer than this build.
    ["sync:newfm:plays", "newfm plays"],
    ["sync:lastfm:constructor", "Operation"],
    ["resync:lastfm:plays", "Operation"],
  ])("labels the sync %s as %s", (type, label) => {
    expect(operationLabel(type)).toBe(label);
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
    ["artists", true],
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

describe("operationSpec", () => {
  it.each([
    ["plays", 0, null],
    ["plays", 1, "Imported 1 play"],
    ["likes", 3, "Imported 3 likes"],
  ])("titles a sync of %s with %i as %s", (kind, count, title) => {
    expect(operationSpec(`sync:spotify:${kind}`)?.title(count)).toBe(title);
  });

  it.each([
    ["likes_export", { exported: 0 }, null],
    ["likes_export", { exported: 2 }, "Sent 2 likes"],
    ["likes_export", { exported: 0, taken_back: 1 }, "Took back 1 like"],
    [
      "likes_export",
      { exported: 5, taken_back: 3 },
      "Sent 5 likes, took back 3 likes",
    ],
    [
      "likes_export",
      { exported: 0, not_taken_back: 2 },
      "Couldn't take back 2 likes",
    ],
    ["playlist_rules", { preferences_applied: 0 }, null],
    [
      "playlist_rules",
      { preferences_applied: 12, tags_applied: 1 },
      "Rated 12 songs, tagged 1 song",
    ],
    [
      "playlist_rules",
      { preferences_applied: 12, playlists_left: 3 },
      "Rated 12 songs, left 3 playlists for the next run",
    ],
  ])(
    "tells each thing that a sync of %s with %o did",
    (kind, counts, title) => {
      expect(operationSpec(`sync:spotify:${kind}`)?.title(0, counts)).toBe(
        title,
      );
    },
  );
});
